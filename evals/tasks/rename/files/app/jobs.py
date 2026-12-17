"""Runs the functions that jobs.json names."""

import json
from pathlib import Path

from app import users


def run(name):
    job = json.loads((Path(__file__).parent / "jobs.json").read_text())[name]
    return getattr(users, job["call"])(*job["args"])
