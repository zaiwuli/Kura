from sqlalchemy import any_, or_, select
from sqlalchemy.orm import Session

from app.models import Cast, CastSubscribe, Movie
from app.modules.crawler import gfriends, metatube
from app.modules.crawler.avbase import av_base
from app.schemas.cast import CastSearchParam
from app.schemas.response import paginated, success
from app.utils import format_datetime
from app.utils.db_lock import acquire_cast_movie_write_lock


def _unique_nonempty_strings(values) -> list[str]:
    items = []
    seen = set()
    for value in values or []:
        normalized = str(value or '').strip()
        if not normalized:
            continue
        lowered = normalized.casefold()
        if lowered in seen:
            continue
        seen.add(lowered)
        items.append(normalized)
    return items


def _normalize_cast_image_url(raw_url: str | None) -> str | None:
    text = str(raw_url or '').strip()
    if not text or text.startswith('/api/v1/img-proxy/telegram/'):
        return None
    if text.startswith('//'):
        return f'https:{text}'
    return text


def _build_cast_search_items(rows):
    items = []
    for cast, subscribe in rows:
        avatar = _normalize_cast_image_url(cast.avatar)
        photo = _normalize_cast_image_url(cast.photo)
        cast_data = {
            'id': cast.id,
            'name': cast.name,
            'cn_name': cast.cn_name,
            'avatar': avatar or photo or '',
            'photo': photo or '',
            'former_name': cast.former_name or [],
        }
        subscribe_data = None
        if subscribe:
            subscribe_data = {
                'id': subscribe.id,
                'cast_id': subscribe.cast_id,
                'status': subscribe.status,
                'max_coactors': subscribe.max_coactors,
                'max_page': subscribe.max_page,
                'replace_max_page': subscribe.replace_max_page,
                'is_single': bool(subscribe.is_single),
                'earliest_release_date': subscribe.earliest_release_date.isoformat() if subscribe.earliest_release_date else None,
                'exclude_vr': bool(subscribe.exclude_vr),
                'filter_id': subscribe.filter_id,
                'priority_id': subscribe.priority_id,
                'create_time': format_datetime(subscribe.create_time),
            }
        cast_data['subscribe'] = subscribe_data
        items.append(cast_data)
    return items



def _load_cast_rows(db: Session, cast_id: int):
    if not cast_id:
        return []
    return (
        db.query(Cast, CastSubscribe)
        .outerjoin(CastSubscribe, CastSubscribe.cast_id == Cast.id)
        .filter(Cast.id == cast_id)
        .all()
    )



def _find_local_cast(db: Session, aliases: list[str]) -> Cast | None:
    aliases = _unique_nonempty_strings(aliases)
    if not aliases:
        return None
    return (
        db.query(Cast)
        .filter(
            or_(
                Cast.name.in_(aliases),
                Cast.cn_name.in_(aliases),
                Cast.former_name.overlap(aliases),
            )
        )
        .order_by(Cast.id.asc())
        .first()
    )



def _upsert_cast_from_network(db: Session, talent: dict):
    if not talent:
        return None

    name = (talent.get('name') or '').strip()
    if not name:
        return None

    acquire_cast_movie_write_lock(db)

    aliases = []
    seen = set()
    for value in [talent.get('name'), *(talent.get('former_name') or [])]:
        alias = (value or '').strip()
        if not alias:
            continue
        lowered = alias.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        aliases.append(alias)

    cast = (
        db.query(Cast)
        .filter(
            or_(
                Cast.name.in_(aliases),
                Cast.former_name.overlap(aliases),
            )
        )
        .order_by(Cast.id.asc())
        .first()
    )
    normalized_avatar = _normalize_cast_image_url(talent.get('avatar'))
    if normalized_avatar:
        normalized_avatar = normalized_avatar[:255]

    if cast is None:
        cast = Cast(
            name=name,
            former_name=list(talent.get('former_name') or aliases),
            avatar=normalized_avatar,
        )
        db.add(cast)
        db.flush()
        return cast

    if normalized_avatar and not _normalize_cast_image_url(cast.avatar):
        cast.avatar = normalized_avatar

    former_names = list(cast.former_name or [])
    for former_name in aliases:
        if former_name and former_name not in former_names:
            former_names.append(former_name)
    cast.former_name = former_names
    db.flush()
    return cast



def search_casts(param: CastSearchParam, db: Session):
    query = db.query(Cast, CastSubscribe).outerjoin(CastSubscribe, CastSubscribe.cast_id == Cast.id)

    if param.keyword:
        keyword = (param.keyword or '').strip()
        like_keyword = f'%{keyword}%'

        movie_cast_subquery = (
            select(Cast.id)
            .select_from(Cast)
            .join(Movie, Cast.id == any_(Movie.casts))
            .filter(Movie.number.ilike(like_keyword))
        )

        query = query.filter(
            or_(
                Cast.name.ilike(like_keyword),
                Cast.cn_name.ilike(like_keyword),
                any_(Cast.former_name).ilike(like_keyword),
                Cast.id.in_(movie_cast_subquery),
            )
        )
    query = query.distinct(Cast.id)
    total = query.count()
    offset = (param.page - 1) * param.page_size
    rows = query.order_by(Cast.id.desc()).offset(offset).limit(param.page_size).all()
    items = _build_cast_search_items(rows)

    return paginated(items, total, param.page, param.page_size)



def network_search_casts(param: CastSearchParam, db: Session):
    keyword = (param.keyword or '').strip()
    if not keyword:
        raise ValueError('Keyword is required')

    used_keyword = keyword
    attempted_keywords = [keyword]
    source = None
    saved_count = 0
    existing_local_cast = _find_local_cast(db, [keyword])
    local_cast = None
    alias_candidates = _unique_nonempty_strings([
        keyword,
        existing_local_cast.name if existing_local_cast is not None else None,
        existing_local_cast.cn_name if existing_local_cast is not None else None,
        *(existing_local_cast.former_name or [] if existing_local_cast is not None else []),
    ])

    talent = av_base.get_talent(keyword)
    if talent:
        source = 'avbase'

    # AvBase 未命中或缺少头像时，先查免费公开 Gfriends 静态头像索引
    if not talent or not _normalize_cast_image_url(talent.get('avatar')):
        gf_avatar, _ = gfriends.lookup_avatar(keyword, aliases=alias_candidates[1:])
        gf_avatar = _normalize_cast_image_url(gf_avatar)
        if gf_avatar:
            if talent:
                talent['avatar'] = gf_avatar
            else:
                talent = {
                    'name': keyword,
                    'former_name': [],
                    'avatar': gf_avatar,
                }
                source = 'gfriends'

    # 仍缺少头像时，使用 MetaTube（携带本地别名）进行兜底补全
    if (not talent or not _normalize_cast_image_url(talent.get('avatar'))) and metatube.is_configured():
        attempted_keywords.extend(alias_candidates)
        mt_actor, _ = metatube.get_actor(keyword, aliases=alias_candidates[1:])
        if isinstance(mt_actor, dict):
            mt_avatar = _normalize_cast_image_url(mt_actor.get('avatar'))
            if talent:
                if mt_avatar:
                    talent['avatar'] = mt_avatar
                talent['former_name'] = _unique_nonempty_strings([
                    *(talent.get('former_name') or []),
                    mt_actor.get('name'),
                    *(mt_actor.get('former_name') or []),
                ])
            elif mt_avatar or mt_actor.get('name'):
                talent = {
                    'name': mt_actor.get('name') or keyword,
                    'former_name': _unique_nonempty_strings(mt_actor.get('former_name') or []),
                    'avatar': mt_avatar,
                }
                source = 'metatube'
                used_keyword = talent['name']

    if talent is None and existing_local_cast is not None:
        local_cast = existing_local_cast
        source = 'local'

    cast = local_cast or _upsert_cast_from_network(db, talent)
    if cast is not None and source in ('avbase', 'gfriends', 'metatube'):
        saved_count = 1

    rows = _load_cast_rows(db, cast.id) if cast is not None else []
    items = _build_cast_search_items(rows)
    total = len(items)
    offset = (param.page - 1) * param.page_size
    paged_items = items[offset: offset + param.page_size]

    return success({
        'keyword': keyword,
        'usedKeyword': used_keyword,
        'attemptedKeywords': _unique_nonempty_strings(attempted_keywords),
        'found': total > 0,
        'savedCount': saved_count,
        'source': source if total > 0 else None,
        **paginated(paged_items, total, param.page, param.page_size)['data'],
    })
