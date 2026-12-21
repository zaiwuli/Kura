from sqlalchemy.orm import Session

from app.models import Cast, CastSubscribe
from app.utils import format_datetime


def _build_cast_map(db: Session, cast_ids: set[int]):
    if not cast_ids:
        return {}

    casts = db.query(Cast).filter(Cast.id.in_(cast_ids)).all()
    cast_subscribes = (
        db.query(CastSubscribe)
        .filter(CastSubscribe.cast_id.in_(cast_ids), CastSubscribe.status.in_(['active', 'paused']))
        .order_by(CastSubscribe.id.desc())
        .all()
    )

    subscribe_map = {}
    for subscribe in cast_subscribes:
        subscribe_map.setdefault(
            subscribe.cast_id,
            {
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
            },
        )

    return {
        c.id: {
            'id': c.id,
            'name': c.name,
            'cn_name': c.cn_name,
            'avatar': c.avatar,
            'photo': c.photo,
            'former_name': c.former_name or [],
            'subscribe': subscribe_map.get(c.id),
        }
        for c in casts
    }
