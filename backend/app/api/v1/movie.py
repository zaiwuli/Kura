from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.services import movie_service, r18_service
from app.core.database import get_db
from app.models import User
from app.schemas.movie import MoviePosterBatchParam, MovieRecommendParam, MovieSearchParam

router = APIRouter()


@router.get('/poster/{number}')
def get_movie_poster(
    number: str,
    fallback_online: bool = True,
    force_refresh: bool = False,
    proxy_url: bool = True,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return r18_service.get_movie_poster(
        number,
        db,
        fallback_online=fallback_online,
        force_refresh=force_refresh,
        proxy_url=proxy_url,
    )


@router.post('/posters/batch')
def get_movie_posters_batch(
    param: MoviePosterBatchParam,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return r18_service.get_movie_posters_batch(param, db)


@router.post('/search')
def search_movies(
    param: MovieSearchParam,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return movie_service.search_movies(param, db)


@router.post('/network-search')
def network_search_movies(
    param: MovieSearchParam,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return movie_service.network_search_movies(param, db)


@router.get('/stats/frequency')
def movie_frequency_stats(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return movie_service.get_movie_frequency_stats(db)


@router.post('/recommend/subscribed')
def recommend_subscribed_movies(
    param: MovieRecommendParam,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return movie_service.recommend_subscribed_movies(param, db)
