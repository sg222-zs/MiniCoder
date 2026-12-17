#!/bin/sh
# Copies the packages of this project. It does not repair: an existing folder has to go first.
set -e
if [ -d node_modules ]; then echo "node_modules exists, remove it first" >&2; exit 1; fi
cp -r packages node_modules
echo installed
