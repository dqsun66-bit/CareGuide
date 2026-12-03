"""Strict, source-labelled contracts for Amap location data."""

import re

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Coordinate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    longitude: float = Field(ge=73, le=136)
    latitude: float = Field(ge=3, le=54)


class HospitalPoi(BaseModel):
    model_config = ConfigDict(extra='forbid')
    hospital_id: str
    name: str
    address: str
    city_name: str | None = None
    district_name: str | None = None
    location: Coordinate
    entrance_location: Coordinate | None = None
    data_tier: Literal['map_poi'] = 'map_poi'
    source_provider: Literal['amap'] = 'amap'
    observed_at: datetime


class ParkingCandidate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    parking_id: str
    name: str
    address: str
    location: Coordinate
    entrance_location: Coordinate | None = None
    parking_type: str | None = None
    distance_to_hospital_m: int | None = None
    available_spaces: int | None = None
    wheelchair_accessible: bool | None = None
    data_tier: Literal['map_poi'] = 'map_poi'
    source_provider: Literal['amap'] = 'amap'
    observed_at: datetime


class RouteRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    origin: Coordinate
    destination: Coordinate
    mode: Literal['walking', 'driving']


class RouteStep(BaseModel):
    model_config = ConfigDict(extra='forbid')
    instruction: str = ''
    distance_m: int | None = None
    duration_seconds: int | None = None
    polyline: list[Coordinate] = Field(default_factory=list)


class MapRoute(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['walking', 'driving']
    distance_m: int
    duration_seconds: int | None = None
    steps: list[RouteStep] = Field(default_factory=list)
    polyline: list[Coordinate] = Field(default_factory=list)
    data_tier: Literal['map_poi'] = 'map_poi'
    source_provider: Literal['amap'] = 'amap'
    wheelchair_verified: Literal[False] = False
    observed_at: datetime


def is_campus_destination(name: str) -> bool:
    # Facilities sharing a hospital's name must not become campus choices.
    return not re.search(r'停车|车库|车场|门诊|急诊|住院部|住院楼|医技楼|'
                         r'食堂|药房|收费处|挂号处|宿舍|公寓|家属区|教学楼|入口|出口|[东南西北正]门|'
                         r'医院.*(?:科室?|病区|病房|栋|座|楼|中心)(?:[（(].*[）)])?$', name)
