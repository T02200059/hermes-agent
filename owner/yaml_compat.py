"""PyYAML-compatible thin facade backed by ``ruamel.yaml`` (upstream main removed PyYAML)."""

from __future__ import annotations

import io
from typing import Any

try:
    from ruamel.yaml import YAML as _RuamelYAML
    from ruamel.yaml.error import YAMLError
except ImportError:  # pragma: no cover - fallback when only PyYAML is installed
    import yaml as _pyyaml

    YAMLError = _pyyaml.YAMLError  # type: ignore[assignment,misc]

    def safe_load(stream: Any) -> Any:
        return _pyyaml.safe_load(stream)

    def safe_dump(data: Any, stream: Any = None, **kwargs: Any) -> str | None:
        return _pyyaml.safe_dump(data, stream=stream, **kwargs)
else:

    def safe_load(stream: Any) -> Any:
        loader = _RuamelYAML(typ="safe", pure=True)
        return loader.load(stream)

    def safe_dump(
        data: Any,
        stream: Any = None,
        *,
        allow_unicode: bool = True,
        sort_keys: bool = True,
        **kwargs: Any,
    ) -> str | None:
        dumper = _RuamelYAML(typ="safe", pure=True)
        dumper.allow_unicode = allow_unicode
        dumper.default_flow_style = kwargs.get("default_flow_style", False)
        if hasattr(dumper, "sort_base_mapping_type_on_output"):
            dumper.sort_base_mapping_type_on_output = sort_keys
        if stream is not None:
            dumper.dump(data, stream)
            return None
        buf = io.StringIO()
        dumper.dump(data, buf)
        return buf.getvalue()
