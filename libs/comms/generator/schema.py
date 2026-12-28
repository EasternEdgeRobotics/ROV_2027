"""Pydantic schema models and field validators for the JSON comms specification."""

from __future__ import annotations

import ipaddress
import math
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    Tag,
    model_validator,
)

from .ir import MAX_FRAME_BYTES

CAN_FD_DLCS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64)
CAN_STD_ID_MAX = (1 << 11) - 1
ENUM_VAL_MAX = (1 << 31) - 1


def _coerce_finite_decimal(v: Any) -> Decimal:
    if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
        raise ValueError(f"must be a number, got {v!r}")
    if isinstance(v, float) and not math.isfinite(v):
        raise ValueError(f"must be finite, got {v!r}")
    if isinstance(v, Decimal):
        dec = v
    else:
        try:
            dec = Decimal(str(v))
        except InvalidOperation as exc:
            raise ValueError(f"not a valid decimal: {v!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"must be finite, got {v!r}")
    return dec


def _coerce_int_or_hex(v: Any) -> int:
    if isinstance(v, bool):
        raise ValueError("cannot be a bool")
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        try:
            return int(v, 0)
        except ValueError as exc:
            raise ValueError(f"not a valid integer/hex string: {v!r}") from exc
    raise ValueError(f"must be an integer or hex string, got {v!r}")


def _validate_multicast_ipv4(v: Any) -> str:
    if not isinstance(v, str):
        raise ValueError("multicast_group must be a string")
    addr = ipaddress.IPv4Address(v)
    if not addr.is_multicast:
        raise ValueError(f"multicast_group {v!r} is not in 224.0.0.0/4")
    return v


def _validate_single_line(v: str) -> str:
    if "\n" in v or "\r" in v:
        raise ValueError(f"must be a single-line string, got {v!r}")
    return v


def _validate_can_fd_dlc(v: int) -> int:
    if v not in CAN_FD_DLCS:
        raise ValueError(f"length_bytes ({v}) must be a valid CAN/CAN-FD DLC {CAN_FD_DLCS}")
    return v


Ident = Annotated[StrictStr, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]*$")]
UpperAlpha = Annotated[StrictStr, Field(pattern=r"^[A-Z]+$")]
SingleLineStr = Annotated[StrictStr, AfterValidator(_validate_single_line)]
FiniteDecimal = Annotated[Decimal, BeforeValidator(_coerce_finite_decimal)]
U8Int = Annotated[int, BeforeValidator(_coerce_int_or_hex), Field(ge=0, le=255)]
CanId = Annotated[int, BeforeValidator(_coerce_int_or_hex), Field(ge=0, le=CAN_STD_ID_MAX)]
CanFdDlc = Annotated[StrictInt, AfterValidator(_validate_can_fd_dlc)]
MulticastIPv4 = Annotated[str, BeforeValidator(_validate_multicast_ipv4)]
EnumValue = Annotated[StrictInt, Field(ge=0, le=ENUM_VAL_MAX)]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UdpOptionsSchema(_StrictModel):
    multicast_group: MulticastIPv4
    port: StrictInt = Field(ge=1, le=65535)


class UdpBusSchema(_StrictModel):
    name: UpperAlpha
    transport: Literal["udp_multicast"] = "udp_multicast"
    max_frame_bytes: StrictInt = Field(default=MAX_FRAME_BYTES, ge=1, le=MAX_FRAME_BYTES)
    options: UdpOptionsSchema


class CanBusSchema(_StrictModel):
    name: UpperAlpha
    transport: Literal["can", "can_fd"]
    max_frame_bytes: StrictInt | None = Field(default=None, ge=1, le=MAX_FRAME_BYTES)

    @model_validator(mode="after")
    def _check_can_bounds(self) -> CanBusSchema:
        if "max_frame_bytes" in self.model_fields_set and self.max_frame_bytes is None:
            raise ValueError("max_frame_bytes must be an integer")
        if self.max_frame_bytes is None:
            self.max_frame_bytes = 8 if self.transport == "can" else MAX_FRAME_BYTES
        elif self.transport == "can" and self.max_frame_bytes > 8:
            raise ValueError("Classical CAN bus cannot exceed 8 bytes")
        return self


def _bus_tag(v: Any) -> str:
    if isinstance(v, dict) and v.get("transport", "udp_multicast") != "udp_multicast":
        return "can"
    return "udp"


BusSchema = Annotated[
    Annotated[UdpBusSchema, Tag("udp")] | Annotated[CanBusSchema, Tag("can")],
    Discriminator(_bus_tag),
]


class NodeSchema(_StrictModel):
    name: UpperAlpha
    buses: list[StrictStr] = Field(min_length=1)
    gateway: StrictBool = False

    @model_validator(mode="after")
    def _check_node(self) -> NodeSchema:
        if len(set(self.buses)) != len(self.buses):
            raise ValueError("Node lists duplicate bus")
        if self.gateway and len(self.buses) < 2:
            raise ValueError("Gateway node must connect to at least 2 buses")
        return self


class EnumSchema(_StrictModel):
    name: Ident
    values: dict[Ident, EnumValue] = Field(min_length=1)


class E2eSchema(_StrictModel):
    counter: StrictBool = False
    checksum: StrictBool = False
    checksum_seed: U8Int | None = None

    @model_validator(mode="after")
    def _check_e2e(self) -> E2eSchema:
        if not self.counter and not self.checksum:
            raise ValueError("e2e must enable 'counter', 'checksum', or both")
        if "checksum_seed" in self.model_fields_set:
            if not self.checksum:
                raise ValueError("e2e specifies 'checksum_seed' without checksum=true")
            if self.checksum_seed is None:
                raise ValueError("checksum_seed must be an integer or hex string")
        return self


class _BaseSignalSchema(_StrictModel):
    name: Ident
    rx_nodes: list[StrictStr] = Field(default_factory=list)
    mia_ms: StrictInt = Field(ge=1)
    start_bit: StrictInt | None = Field(default=None, ge=0, lt=MAX_FRAME_BYTES * 8)

    @model_validator(mode="after")
    def _check_start_bit_not_null(self) -> _BaseSignalSchema:
        if "start_bit" in self.model_fields_set and self.start_bit is None:
            raise ValueError("start_bit must be an integer")
        return self


class EnumSignalSchema(_BaseSignalSchema):
    enum: StrictStr
    default: StrictStr | None = None

    @model_validator(mode="after")
    def _check_default_not_null(self) -> EnumSignalSchema:
        if "default" in self.model_fields_set and self.default is None:
            raise ValueError("enum default must be a member name string")
        return self


class NumericSignalSchema(_BaseSignalSchema):
    min: FiniteDecimal
    max: FiniteDecimal
    resolution: FiniteDecimal = Decimal(1)
    offset: FiniteDecimal | None = None
    discrete: StrictBool | None = None
    default: FiniteDecimal | None = None
    unit: SingleLineStr = ""

    @model_validator(mode="after")
    def _check_numeric(self) -> NumericSignalSchema:
        for field_name in ("offset", "discrete", "default"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        if self.min >= self.max:
            raise ValueError(f"min ({self.min}) must be < max ({self.max})")
        if self.resolution <= 0:
            raise ValueError(f"resolution must be > 0, got {self.resolution}")
        if self.offset is not None and self.offset > self.min:
            raise ValueError(f"offset ({self.offset}) must be <= min ({self.min})")
        if self.default is not None and not (self.min <= self.default <= self.max):
            raise ValueError(f"default ({self.default}) outside [{self.min}, {self.max}]")
        return self


def _signal_tag(v: Any) -> str:
    return "enum" if isinstance(v, dict) and "enum" in v else "numeric"


SignalSchema = Annotated[
    Annotated[EnumSignalSchema, Tag("enum")] | Annotated[NumericSignalSchema, Tag("numeric")],
    Discriminator(_signal_tag),
]


class MessageSchema(_StrictModel):
    name: Ident
    tx_node: StrictStr
    buses: list[StrictStr] = Field(min_length=1)
    id: CanId
    period_ms: StrictInt = Field(ge=1)
    length_bytes: CanFdDlc | None = None
    e2e: E2eSchema | None = None
    signals: list[SignalSchema] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_message(self) -> MessageSchema:
        for field_name in ("length_bytes", "e2e"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        if len(set(self.buses)) != len(self.buses):
            raise ValueError("Message lists duplicate bus")
        return self


class NetworkSchema(_StrictModel):
    buses: list[BusSchema] = Field(min_length=1)
    nodes: list[NodeSchema] = Field(min_length=1)
    enums: list[EnumSchema] = Field(default_factory=list)
    messages: list[MessageSchema] = Field(min_length=1)
