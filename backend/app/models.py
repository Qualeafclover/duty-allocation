"""いくつかのファイルで使う、リクエストの形"""
from pydantic import BaseModel, Field


class UserCreate(BaseModel):
    login_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=200)


class ActiveUpdate(BaseModel):
    is_active: bool
