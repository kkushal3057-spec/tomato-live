from typing import Any

from pydantic import BaseModel, Field, ConfigDict


class Location(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    restaurant_id: str = Field(min_length=1)
    total: float = Field(gt=0)
    items: list[Any] = Field(min_length=1)
    delivery_location: Location


class StatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str = Field(min_length=1)


class SupportAsk(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str = Field(min_length=1)
    question: str = Field(min_length=1)


class EvalActors(BaseModel):
    model_config = ConfigDict(extra="forbid")
    riders: int = Field(ge=1, le=500)
    restaurants: int = Field(ge=1, le=100)
    customers: int = Field(ge=1, le=100)
    near: Location
    rider_capacity: int = Field(default=2, ge=1, le=10)
