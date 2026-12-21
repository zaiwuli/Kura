"""本地 `7zzs` 安全解压 Worker（针对绿联 NAS 8GB 内存环境强化）。

硬红线与安全策略：
- 全局强串行 `concurrency = 1`（进程内 `threading.Semaphore(1)` + 目录级锁）
- 两阶段预检：`7zzs l -slt -ba` 解析字典大小（强校验 `<= max_dict_mb`，默认 256 MiB）
  并扫描路径穿越（`../`、绝对路径）与符号链接/硬链接逃逸
- 安全解压：强制 `-mmt=1 -y -spd -snl -sccUTF-8`
- 密码严禁拼入命令行 `-p<pwd>`（防止 `/proc/<pid>/cmdline` 泄露），一律经 `stdin` 传入
- Linux 下通过 `preexec_fn` 限制 `RLIMIT_AS`（默认 1 GiB），全平台超时 1800s
- 解压前校验可用磁盘空间 >= `work_reserve_bytes`（默认 64 MiB）
- 解压期间后台监控线程每秒统计 staging 总字节，超限立即中止子进程并清理
- 吸收 `Ark` `MapLongName`：UTF-8 字节长度 > 240 的输出文件名保留扩展名截断并拼 `~<sha256前4字节hex>`
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Optional

from app.utils.log import logger

try:
    import resource  # type: ignore
except ImportError:  # Windows 环境无 resource 模块
    resource = None

DEFAULT_MAX_DICT_MB = 256
DEFAULT_MAX_STAGING_GB = 25
DEFAULT_WORK_RESERVE_BYTES = 64 * 1024 * 1024  # 64 MiB
DEFAULT_MEMORY_LIMIT_BYTES = 1 * 1024 * 1024 * 1024  # 1 GiB
DEFAULT_TIMEOUT_SECONDS = 1800
MAX_FILENAME_UTF8_BYTES = 240
NO_PASSWORD_SENTINEL = "__no_password__"

# 全局强串行锁（concurrency = 1）
_EXTRACT_SEMAPHORE = threading.Semaphore(1)
_DIR_LOCKS_GUARD = threading.Lock()
_DIR_LOCKS: dict[str, threading.Lock] = {}

_DICT_TOKEN_RE = re.compile(
    r"(?i)\b(?:LZMA2?|PPMD|BZIP2|DEFLATE64?):(\d+(?:\.\d+)?)([kmg]?b?)?\b"
)
_WINDOWS_DRIVE_RE = re.compile(r"^[a-zA-Z]:")


class ExtractSecurityError(RuntimeError):
    """本地解压安全校验或资源熔断异常。"""


@dataclass
class LocalExtractResult:
    """本地解压执行结果。"""

    ok: bool
    output_dir: str = ""
    name_mapping: dict[str, str] = field(default_factory=dict)
    max_dict_mb: float = 0.0
    staging_bytes: int = 0
    extracted_files: int = 0
    extracted_file_paths: list[str] = field(default_factory=list)
    error_message: str = ""


def _get_dir_lock(target_dir: Path) -> threading.Lock:
    key = str(target_dir.resolve()) if target_dir.exists() else os.path.abspath(str(target_dir))
    with _DIR_LOCKS_GUARD:
        lock = _DIR_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DIR_LOCKS[key] = lock
        return lock


def find_7z_binary() -> Optional[str]:
    """按优先级探测 `SEVENZIP_BIN` / `7zzs` / `7zz` / `7z` 可执行文件。"""
    env_bin = str(os.environ.get("SEVENZIP_BIN") or "").strip()
    if env_bin:
        return env_bin
    for name in ("7zzs", "7zz", "7z"):
        found = shutil.which(name)
        if found:
            return found
    return None


def parse_method_dict_mb(slt_output: str) -> float:
    """从 `7zzs l -slt -ba` 输出解析压缩算法字典大小上限（单位 MiB）。"""
    max_mb = 0.0
    for line in str(slt_output or "").splitlines():
        stripped = line.strip()
        if not stripped.startswith("Method ="):
            continue
        method_val = stripped.split("=", 1)[1].strip()
        for match in _DICT_TOKEN_RE.finditer(method_val):
            raw_num = float(match.group(1))
            unit = (match.group(2) or "").lower()
            if unit in ("g", "gb"):
                dict_mb = raw_num * 1024.0
            elif unit in ("m", "mb"):
                dict_mb = raw_num
            elif unit in ("k", "kb"):
                dict_mb = raw_num / 1024.0
            else:
                # 7z 无单位整数通常为 2 的幂次字节数（如 LZMA2:24 => 2^24 = 16 MiB）
                if 1 <= raw_num <= 40 and raw_num.is_integer():
                    dict_mb = (2 ** int(raw_num)) / (1024.0 * 1024.0)
                else:
                    dict_mb = raw_num / (1024.0 * 1024.0)
            if dict_mb > max_mb:
                max_mb = dict_mb
    return round(max_mb, 3)


def _is_unsafe_path(raw_path: str) -> Optional[str]:
    text = str(raw_path or "").strip()
    if not text:
        return None
    normalized = text.replace("\\", "/")
    if normalized.startswith("/") or normalized.startswith("//"):
        return f"检测到绝对路径: {text}"
    if _WINDOWS_DRIVE_RE.match(text):
        return f"检测到盘符绝对路径: {text}"
    parts = PurePosixPath(normalized).parts
    if ".." in parts:
        return f"检测到路径穿越(../): {text}"
    return None


def validate_archive_paths(slt_output: str) -> list[str]:
    """扫描 `7zzs l -slt -ba` 输出，拦截路径穿越、绝对路径与符号/硬链接逃逸。"""
    violations: list[str] = []
    for line in str(slt_output or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("Path ="):
            path_val = stripped.split("=", 1)[1].strip()
            reason = _is_unsafe_path(path_val)
            if reason:
                violations.append(reason)
        elif stripped.startswith("Symbolic Link ="):
            link_target = stripped.split("=", 1)[1].strip()
            if link_target:
                reason = _is_unsafe_path(link_target)
                if reason:
                    violations.append(f"符号链接逃逸({reason})")
        elif stripped.startswith("Hard Link ="):
            link_target = stripped.split("=", 1)[1].strip()
            if link_target:
                reason = _is_unsafe_path(link_target)
                if reason:
                    violations.append(f"硬链接逃逸({reason})")
    return violations


def map_long_name(filename: str, max_bytes: int = MAX_FILENAME_UTF8_BYTES) -> tuple[str, bool]:
    """超长文件名安全映射（吸收 `Ark` `MapLongName`）。

    若 UTF-8 字节长度超过 `max_bytes`（默认 240），保留扩展名截断并拼接 `~<sha256前4字节hex>`。
    """
    raw = str(filename or "")
    encoded = raw.encode("utf-8")
    if len(encoded) <= max_bytes:
        return raw, False

    digest_hex = hashlib.sha256(encoded).hexdigest()[:8]
    suffix_hash = f"~{digest_hex}"

    # 仅保留合理长度的扩展名
    if "." in raw and not raw.startswith("."):
        stem, ext = os.path.splitext(raw)
        if len(ext.encode("utf-8")) > 32:
            stem, ext = raw, ""
    else:
        stem, ext = raw, ""

    ext_bytes = ext.encode("utf-8")
    hash_bytes = suffix_hash.encode("utf-8")
    allowed_stem_bytes = max(1, max_bytes - len(ext_bytes) - len(hash_bytes))

    # 安全截断 UTF-8，避免切断多字节字符
    truncated_stem_bytes = stem.encode("utf-8")[:allowed_stem_bytes]
    while truncated_stem_bytes:
        try:
            truncated_stem = truncated_stem_bytes.decode("utf-8")
            break
        except UnicodeDecodeError:
            truncated_stem_bytes = truncated_stem_bytes[:-1]
    else:
        truncated_stem = "f"

    return f"{truncated_stem}{suffix_hash}{ext}", True


def apply_long_name_mapping(root_dir: Path, max_bytes: int = MAX_FILENAME_UTF8_BYTES) -> dict[str, str]:
    """对解压输出目录自底向上执行超长文件名安全映射，返回 `{原相对路径: 新相对路径}`。"""
    mapping: dict[str, str] = {}
    if not root_dir.exists():
        return mapping

    for dirpath, dirnames, filenames in os.walk(root_dir, topdown=False):
        current = Path(dirpath)
        for name in [*filenames, *dirnames]:
            new_name, changed = map_long_name(name, max_bytes=max_bytes)
            if not changed:
                continue
            src = current / name
            dst = current / new_name
            if not src.exists():
                continue
            try:
                old_rel = str(src.relative_to(root_dir)).replace("\\", "/")
                new_rel = str(dst.relative_to(root_dir)).replace("\\", "/")
                src.rename(dst)
                mapping[old_rel] = new_rel
            except OSError as exc:
                logger.warning(f"超长文件名映射重命名失败 | src={src}, error={exc}")
    return mapping


def get_directory_size(path: Path) -> int:
    """统计目录当前总字节数。"""
    total = 0
    if not path.exists():
        return 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for fname in filenames:
            fp = Path(dirpath) / fname
            try:
                if not fp.is_symlink():
                    total += fp.stat().st_size
            except OSError:
                continue
    return total


def check_staging_disk_space(staging_dir: Path, reserve_bytes: int = DEFAULT_WORK_RESERVE_BYTES) -> None:
    """校验临时解压目录所在磁盘可用空间至少大于预留值。"""
    probe = staging_dir
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(str(probe))
    if usage.free < reserve_bytes:
        raise ExtractSecurityError(
            f"本地临时目录可用空间不足（剩余 {usage.free // (1024 * 1024)} MiB，"
            f"至少需要 {reserve_bytes // (1024 * 1024)} MiB）"
        )


def _make_memory_limit_preexec(memory_limit_bytes: int):
    """生成 Linux 子进程 `RLIMIT_AS` 限制钩子；Windows 下返回 None。"""
    if os.name != "posix" or resource is None or memory_limit_bytes <= 0:
        return None

    def _apply_limit() -> None:
        resource.setrlimit(resource.RLIMIT_AS, (memory_limit_bytes, memory_limit_bytes))

    return _apply_limit


def _build_extract_command(bin_path: str, archive_path: Path, output_dir: Path, *, has_password: bool) -> list[str]:
    """构造 `7zzs` 安全解压命令行（严禁将明文密码拼入参数）。"""
    cmd = [
        bin_path,
        "x",
        "-mmt=1",
        "-y",
        "-spd",
        "-snl",
        "-sccUTF-8",
    ]
    if not has_password:
        # 避免无密码时子进程挂起等待交互输入
        cmd.append(f"-p{NO_PASSWORD_SENTINEL}")
    cmd.extend([f"-o{output_dir}", str(archive_path)])
    return cmd


def _build_list_command(bin_path: str, archive_path: Path, *, has_password: bool) -> list[str]:
    """构造 `7zzs l -slt -ba` 预检命令行（严禁将明文密码拼入参数）。"""
    cmd = [bin_path, "l", "-slt", "-ba"]
    if not has_password:
        cmd.append(f"-p{NO_PASSWORD_SENTINEL}")
    cmd.append(str(archive_path))
    return cmd


def run_local_extract(
    archive_path: str | Path,
    output_dir: str | Path,
    *,
    password: str = "",
    bin_path: Optional[str] = None,
    max_dict_mb: float = DEFAULT_MAX_DICT_MB,
    max_staging_bytes: int = DEFAULT_MAX_STAGING_GB * 1024 * 1024 * 1024,
    work_reserve_bytes: int = DEFAULT_WORK_RESERVE_BYTES,
    memory_limit_bytes: int = DEFAULT_MEMORY_LIMIT_BYTES,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    monitor_interval: float = 1.0,
) -> LocalExtractResult:
    """执行两阶段本地 `7zzs` 安全解压（串行 + 字典校验 + 路径穿越拦截 + stdin 传密 + 容量监控）。"""
    archive = Path(archive_path)
    out_dir = Path(output_dir)
    if not archive.exists():
        return LocalExtractResult(ok=False, error_message=f"待解压文件不存在: {archive}")

    exe = bin_path or find_7z_binary()
    if not exe:
        return LocalExtractResult(ok=False, error_message="未检测到 7zzs / 7zz / 7z 可执行文件，请检查安装或 SEVENZIP_BIN 环境变量")

    out_dir.mkdir(parents=True, exist_ok=True)
    has_password = bool(password)
    stdin_payload = f"{password}\n" if has_password else None
    preexec = _make_memory_limit_preexec(memory_limit_bytes)

    with _EXTRACT_SEMAPHORE:
        with _get_dir_lock(out_dir):
            # 0. 检查可用磁盘空间
            try:
                check_staging_disk_space(out_dir, reserve_bytes=work_reserve_bytes)
            except ExtractSecurityError as exc:
                return LocalExtractResult(ok=False, error_message=str(exc))

            # 1. 第一阶段：l -slt -ba 预检
            list_cmd = _build_list_command(exe, archive, has_password=has_password)
            try:
                list_proc = subprocess.run(
                    list_cmd,
                    input=stdin_payload,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=min(timeout_seconds, 120),
                    preexec_fn=preexec,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return LocalExtractResult(ok=False, error_message="压缩包预检超时")
            except OSError as exc:
                return LocalExtractResult(ok=False, error_message=f"启动预检进程失败：{exc}")

            slt_output = f"{list_proc.stdout or ''}\n{list_proc.stderr or ''}"
            if list_proc.returncode != 0:
                return LocalExtractResult(
                    ok=False,
                    error_message=f"压缩包预检失败（返回码={list_proc.returncode}）：{slt_output.strip()[:300]}",
                )

            dict_mb = parse_method_dict_mb(slt_output)
            if dict_mb > float(max_dict_mb):
                return LocalExtractResult(
                    ok=False,
                    max_dict_mb=dict_mb,
                    error_message=f"压缩包字典大小 {dict_mb} MiB 超过安全上限 {max_dict_mb} MiB，已拒绝解压防 OOM",
                )

            violations = validate_archive_paths(slt_output)
            if violations:
                return LocalExtractResult(
                    ok=False,
                    max_dict_mb=dict_mb,
                    error_message=f"压缩包存在安全风险，已拦截解压：{'; '.join(violations[:5])}",
                )

            # 2. 第二阶段：安全解压（密码走 stdin，后台线程监控 staging 目录大小）
            extract_cmd = _build_extract_command(exe, archive, out_dir, has_password=has_password)
            stop_monitor = threading.Event()
            exceeded_flag = threading.Event()
            observed_size = {"bytes": 0}

            proc = subprocess.Popen(
                extract_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                preexec_fn=preexec,
            )

            def _monitor_staging() -> None:
                while not stop_monitor.wait(timeout=max(0.05, float(monitor_interval))):
                    current_bytes = get_directory_size(out_dir)
                    observed_size["bytes"] = max(observed_size["bytes"], current_bytes)
                    if current_bytes > max_staging_bytes:
                        exceeded_flag.set()
                        try:
                            proc.terminate()
                            proc.wait(timeout=5)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                        break

            monitor_thread = threading.Thread(target=_monitor_staging, daemon=True)
            monitor_thread.start()
            try:
                stdout_text, stderr_text = proc.communicate(
                    input=stdin_payload,
                    timeout=timeout_seconds,
                )
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                shutil.rmtree(out_dir, ignore_errors=True)
                return LocalExtractResult(
                    ok=False,
                    max_dict_mb=dict_mb,
                    error_message=f"本地解压超过超时限制 {timeout_seconds}s，已中止并清理临时目录",
                )
            finally:
                stop_monitor.set()
                monitor_thread.join(timeout=2)

            if exceeded_flag.is_set():
                shutil.rmtree(out_dir, ignore_errors=True)
                return LocalExtractResult(
                    ok=False,
                    max_dict_mb=dict_mb,
                    staging_bytes=observed_size["bytes"],
                    error_message=f"解压产出体积超过安全上限 {max_staging_bytes} 字节，已熔断中止并清理临时目录",
                )

            if proc.returncode != 0:
                detail = (stderr_text or stdout_text or "").strip()[:300]
                return LocalExtractResult(
                    ok=False,
                    max_dict_mb=dict_mb,
                    error_message=f"本地 7zzs 解压失败（返回码={proc.returncode}）：{detail}",
                )

            final_size = get_directory_size(out_dir)
            name_mapping = apply_long_name_mapping(out_dir)
            extracted_file_paths = [
                str((Path(dp) / f).relative_to(out_dir)).replace("\\", "/")
                for dp, _dn, fns in os.walk(out_dir)
                for f in fns
            ]
            return LocalExtractResult(
                ok=True,
                output_dir=str(out_dir),
                name_mapping=name_mapping,
                max_dict_mb=dict_mb,
                staging_bytes=final_size,
                extracted_files=len(extracted_file_paths),
                extracted_file_paths=extracted_file_paths,
            )
