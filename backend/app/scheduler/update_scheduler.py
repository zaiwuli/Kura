import json
from datetime import datetime
from typing import Any

from app.api.services.update_service import check_update
from app.core.database import session_scope
from app.enums import SystemConfigEnum
from app.models import Config
from app.modules.notification.manager import pushManager
from app.utils.wrapper import task_monitor


def _load_notify_state() -> dict[str, Any]:
    with session_scope() as session:
        config = session.query(Config).filter(Config.key == SystemConfigEnum.UPDATE_CHECK_NOTIFY_STATE.value).first()
        if not config or not config.content:
            return {}

        try:
            payload = json.loads(str(config.content))
        except json.JSONDecodeError:
            value = str(config.content).strip()
            return {'latest_version': value} if value else {}

    return payload if isinstance(payload, dict) else {}


def _save_notify_state(latest_version: str):
    payload = {
        'latest_version': latest_version,
        'notified_at': datetime.now().isoformat(),
    }
    with session_scope() as session:
        config = session.query(Config).filter(Config.key == SystemConfigEnum.UPDATE_CHECK_NOTIFY_STATE.value).first()
        if config is None:
            config = Config()
            config.key = SystemConfigEnum.UPDATE_CHECK_NOTIFY_STATE.value
            session.add(config)
        config.content = json.dumps(payload, ensure_ascii=False)


def _build_update_message(payload: dict) -> str:
    latest_version = payload.get('latest_version') or '--'
    current_version = payload.get('current_version') or '--'
    lines = [
        f'🚀 Immortal 发现新版本 {latest_version}',
        f'当前版本：{current_version}',
        f'最新版本：{latest_version}',
    ]

    latest_pushed_at = payload.get('latest_pushed_at')
    if latest_pushed_at:
        lines.append(f'发布时间：{latest_pushed_at}')

    release_notes = payload.get('release_notes') or []
    if isinstance(release_notes, list) and release_notes:
        lines.append('')
        lines.append('更新说明：')
        lines.extend(f'- {str(note).strip()}' for note in release_notes if str(note).strip())

    return '\n'.join(lines)


@task_monitor
def check_version_update_and_notify(force_refresh: bool = True, _task_context=None):
    payload = check_update(force_refresh=force_refresh)
    latest_version = str(payload.get('latest_version') or '').strip() or None
    current_version = str(payload.get('current_version') or '').strip() or None
    release_notes_version = str(payload.get('release_notes_version') or '').strip() or None

    result = {
        'current_version': current_version,
        'latest_version': latest_version,
        'release_notes_version': release_notes_version,
        'has_update': bool(payload.get('has_update')),
        'comparable': bool(payload.get('comparable')),
        'notified': False,
        'reason': None,
        'release_notes_url': payload.get('release_notes_url'),
        'docker_hub_url': payload.get('docker_hub_url'),
    }

    if not latest_version:
        result['reason'] = payload.get('error') or 'latest_version_unavailable'
        return result

    if not payload.get('has_update'):
        result['reason'] = 'no_update' if payload.get('comparable') else 'not_comparable'
        return result

    notify_state = _load_notify_state()
    last_notified_version = str(notify_state.get('latest_version') or '').strip() or None
    if last_notified_version == latest_version:
        result['reason'] = 'already_notified'
        return result

    pushManager.send(_build_update_message(payload), title='🆕 版本更新')
    _save_notify_state(latest_version)

    result['notified'] = True
    result['reason'] = 'notified'
    return result
