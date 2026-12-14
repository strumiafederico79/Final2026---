from __future__ import annotations

import inspect
import math
import re
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator

SOURCE_ID_PATTERN = re.compile(r"^[a-f0-9]{16,128}$")


def _is_valid_source_id(value: str) -> bool:
    return bool(SOURCE_ID_PATTERN.fullmatch(value or ""))


def _annotation_from_default(default: Any) -> Any:
    if default is None:
        return Optional[str]
    if isinstance(default, bool):
        return bool
    if isinstance(default, int) and not isinstance(default, bool):
        return int
    if isinstance(default, float):
        return float
    if isinstance(default, str):
        return str
    return Any


def _build_preview_params_model() -> type[BaseModel]:
    """Infer PreviewParams from the process_audio signature.

    FIX B4: el modelo se construye LAZY (ver get_preview_params_model):
    importar este módulo ya no ejecuta esto. Ojo con la promesa anterior:
    la primera validación de un PreviewRequest SÍ construye el modelo en
    el proceso principal (ahí valida el router) — pero en la práctica no
    agrega costo, porque app.py ya importa mastering en el arranque."""
    try:
        from backend.mastering import process_audio
    except ImportError:  # pragma: no cover - direct uvicorn app:app
        from mastering import process_audio

    fields: dict[str, tuple[Any, Any]] = {}
    sig = inspect.signature(process_audio)
    excluded = {"input_path", "progress_cb", "preview_seconds"}
    for name, parameter in sig.parameters.items():
        if name in excluded or parameter.kind in (inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL):
            continue
        default = parameter.default
        if default is inspect.Parameter.empty:
            annotation = parameter.annotation if parameter.annotation is not inspect.Parameter.empty else Any
            fields[name] = (annotation, ...)
        else:
            fields[name] = (_annotation_from_default(default), default)

    class _Base(BaseModel):
        model_config = ConfigDict(extra="forbid", validate_assignment=True)

        @field_validator("*", mode="after")
        @classmethod
        def validate_values(cls, value: Any) -> Any:
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("Los parámetros numéricos deben ser finitos")
            return value

    return create_model(
        "PreviewParams",
        __base__=_Base,
        __module__=__name__,
        **fields,
    )


_PreviewParamsModel: Optional[type[BaseModel]] = None


def get_preview_params_model() -> type[BaseModel]:
    """Construye (una sola vez, cacheado) y devuelve el modelo PreviewParams.

    Recién en el primer uso se importa mastering para introspeccionar la
    firma de process_audio — importar este módulo no toca el stack DSP."""
    global _PreviewParamsModel
    if _PreviewParamsModel is None:
        _PreviewParamsModel = _build_preview_params_model()
    return _PreviewParamsModel


def __getattr__(name: str):
    # PEP 562: `from preview_contracts import PreviewParams` sigue funcionando
    # y dispara la construcción lazy recién en ese momento.
    if name == "PreviewParams":
        return get_preview_params_model()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_source_id: str = Field(min_length=16, max_length=128)
    preview_duration_sec: int = Field(default=25, ge=1, le=25)
    # FIX B4: el tipo concreto es PreviewParams (lazy, ver arriba); el
    # validador before lo materializa en el primer uso. Se anota Any para
    # que definir esta clase NO requiera construir el modelo en import-time.
    params: Any

    @field_validator("params", mode="before")
    @classmethod
    def _validate_params(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return get_preview_params_model()(**value)
        return value

    @field_validator("preview_source_id")
    @classmethod
    def validate_source_id(cls, value: str) -> str:
        if not _is_valid_source_id(value):
            raise ValueError("preview_source_id inválido")
        return value


class PreviewSourceResponse(BaseModel):
    source_id: str
    duration_sec: float = Field(gt=0, le=25)
    source_sha256: str = Field(min_length=64, max_length=64)
