"""The cases, in the order of a run."""
from . import asyncpool, configs, gitrescue, ledger, logs, monorepo, rename, session, sqlspeed, todo, ttlcache, vm

CASES = {m.NAME: m for m in (ledger, ttlcache, rename, logs, sqlspeed, todo, vm, gitrescue, asyncpool, configs,
                             monorepo, session)}
SEED = 20261220
