"""An AI coding agent that runs locally, with a web page and a command line."""

__version__ = "0.34.0"

from minicoder.agent import Agent
from minicoder.config import Config
from minicoder.llm import LLM
from minicoder.tools import ALL_TOOLS

__all__ = ["ALL_TOOLS", "LLM", "Agent", "Config", "__version__"]
