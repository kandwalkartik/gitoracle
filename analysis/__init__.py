"""GitOracle 2.0: independent deterministic source comparison."""
from .parser import index_directory, index_sources
from .report import analyze

__all__ = ["analyze", "index_directory", "index_sources"]
