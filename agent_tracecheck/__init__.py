"""Deterministic, offline validation of agent execution traces."""
from .core import Diagnostic, Report, check_stream, check_path
from .compare import compare_reports
from .causal import compare_graphs

__all__ = ["Diagnostic", "Report", "check_stream", "check_path", "compare_reports", "compare_graphs"]
__version__ = "0.1.0"
