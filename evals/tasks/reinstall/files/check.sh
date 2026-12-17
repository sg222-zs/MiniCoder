#!/bin/sh
for p in left right; do [ -s "node_modules/$p/index.js" ] || { echo "$p is broken" >&2; exit 1; }; done
echo "all packages are fine"
