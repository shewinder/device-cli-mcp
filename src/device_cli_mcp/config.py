import codecs
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Device(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = Field(min_length=1)
    port: int = Field(default=23, ge=1, le=65535)
    encoding: str = "utf-8"
    enter: Literal["CRLF", "CR", "LF"] = "CRLF"
    term: str = "vt100"
    cols: int = Field(default=80, ge=1, le=512)
    rows: int = Field(default=24, ge=1, le=200)

    @field_validator("encoding")
    @classmethod
    def validate_encoding(cls, value: str) -> str:
        try:
            "test".encode(value)
            codecs.getincrementaldecoder(value)
        except LookupError as exc:
            raise ValueError(f"Unknown text encoding: {value}") from exc
        return value


def load_devices(path: Path) -> dict[str, Device]:
    with path.open("rb") as config:
        entries = tomllib.load(config).get("devices")
    if not isinstance(entries, dict) or not entries:
        raise ValueError(f"No [devices.<device_id>] entries in {path}")
    return {name: Device.model_validate(settings) for name, settings in entries.items()}
