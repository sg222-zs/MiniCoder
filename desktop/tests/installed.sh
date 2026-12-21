# Does the installed program start, with the Python that it brings along, and end with all that it has started?
set -eu
export WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1 # there are no user namespaces in Docker
Xvfb :99 -screen 0 1280x800x24 > /dev/null 2>&1 & # not xvfb-run: it hangs as the first process of a container
export DISPLAY=:99
sleep 1
pocket-harness-desktop > /tmp/log 2>&1 &
shell=$!
wait_for() { # seconds, command
  for _ in $(seq $(($1 * 10))); do "${@:2}" > /dev/null 2>&1 && return; sleep 0.1; done
  echo "gave up waiting for: ${*:2}"; cat /tmp/log; ps -ef; exit 1
}
host() { pgrep -f "/runtime/bin/python3 .*pocket_harness.host.pipe"; }
gone() { ! host && ! kill -0 $shell; }

wait_for 30 host
echo "the host runs on $(readlink /proc/$(host)/exe)"
sleep 3 # the page has asked its first questions by now
host > /dev/null || { echo "the host has ended"; cat /tmp/log; exit 1; }
if cat /proc/net/tcp /proc/net/tcp6 | awk '$4 == "0A"' | grep -q .; then echo "somebody listens on a port"; exit 1; fi
kill -9 $shell
wait_for 20 gone
echo "nothing is left after the shell was killed"
