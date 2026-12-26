"""Deterministic, offline validation of agent execution traces."""
from .core import Diagnostic, Report, check_stream, check_path

__all__ = ["Diagnostic", "Report", "check_stream", "check_path"]
__version__ = "0.1.0"
