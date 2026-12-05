"""dbio - import CSV ke MariaDB dengan aman."""

from .version import VERSION

from .audit import prune_logs, sanitize_argv
from .config import load_config, parse_ref
from .connection import CFG, chunked
from .errors import DbioError
from .filters import WhereError, build_where, evaluate, like_to_regex
from .models import FileSpec, Grant, RefResult, RefSpec, Row, Settings, TablePlan
from .normalize import RULES, normalize
from .privileges import has_privilege, parse_grants
from .staging import fast_csv_text, fast_enabled

__version__ = VERSION

__all__ = [
    "VERSION", "CFG", "RULES", "DbioError", "WhereError",
    "FileSpec", "Grant", "RefResult", "RefSpec", "Row", "Settings", "TablePlan",
    "build_where", "evaluate", "like_to_regex", "normalize", "chunked", "load_config", "parse_ref",
    "fast_csv_text", "fast_enabled", "has_privilege", "parse_grants",
    "prune_logs", "sanitize_argv",
]
