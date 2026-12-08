import codecs
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Host = Annotated[str, Field(min_length=1, description="Device IP address or hostname")]
Port = Annotated[int, Field(ge=1, le=65535)]
Enter = Literal["CRLF", "CR", "LF"]
Protocol = Literal["telnet", "ssh"]
Columns = Annotated[int, Field(ge=1, le=512)]
Rows = Annotated[int, Field(ge=1, le=200)]


class Device(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: Host
    port: Port = 23
    encoding: str = "utf-8"
    enter: Enter = "CRLF"
    term: str = "vt100"
    cols: Columns = 80
    rows: Rows = 24

    @classmethod
    def for_protocol(cls, host: str, protocol: Protocol, port: int | None, enter: Enter | None, **settings):
        if port is None:
            port = 22 if protocol == "ssh" else 23
        if enter is None:
            enter = "CR" if protocol == "ssh" else "CRLF"
        return cls(host=host, port=port, enter=enter, **settings)

    @field_validator("encoding")
    @classmethod
    def validate_encoding(cls, value: str) -> str:
        try:
            "test".encode(value)
            codecs.getincrementaldecoder(value)
        except LookupError as exc:
            raise ValueError(f"Unknown text encoding: {value}") from exc
        return value
