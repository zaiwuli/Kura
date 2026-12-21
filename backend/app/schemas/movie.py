from typing import Optional

from pydantic import BaseModel, Field


class MovieSearchParam(BaseModel):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)
    keyword: Optional[str] = None


class MovieRecommendParam(BaseModel):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=12, ge=1, le=100)


class MoviePosterBatchParam(BaseModel):
    numbers: list[str] = Field(..., min_length=1, max_length=100)
    fallback_online: bool = False
    max_online_lookups: int = Field(default=10, ge=0, le=20)
    proxy_url: bool = True

