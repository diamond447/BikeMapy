#!/bin/sh
# Keep Nginx access and diagnostic output machine-readable. Access logs stay
# on stdout; this adapter converts Nginx's otherwise plain stderr lines.
set -eu

error_pipe="/tmp/nginx-error.$$"
trap 'rm -f "$error_pipe"' EXIT
# A killed container keeps its files, and the script has the same PID when it starts again.
rm -f "$error_pipe"
mkfifo "$error_pipe"
awk '
  function escape(value) {
    # Redact addresses, queries, tokens and upstream URLs from Nginx errors.
    gsub(/\?[^ ]*/, "", value)
    gsub(/[Tt][Oo][Kk][Ee][Nn][=:][^ ,]*/, "token=[REDACTED]", value)
    gsub(/[Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn]:[^ ,]*/, "authorization:[REDACTED]", value)
    gsub(/upstream: [^,]*/, "upstream: [REDACTED]", value)
    gsub(/[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*/, "[REDACTED_IP]", value)
    gsub(/[0-9A-Fa-f][0-9A-Fa-f:]*:[0-9A-Fa-f:]+/, "[REDACTED_IP]", value)
    gsub(/\\/, "\\\\", value)
    gsub(/"/, "\\\"", value)
    gsub(/[[:cntrl:]]/, " ", value)
    return value
  }
  { printf "{\"level\":\"error\",\"logger\":\"nginx\",\"message\":\"%s\"}\n", escape($0); fflush() }
' < "$error_pipe" &
logger_pid=$!
nginx -g 'daemon off;' 2>"$error_pipe" &
nginx_pid=$!
# The nginx image stops with SIGQUIT: finish the requests in progress, then exit.
trap 'kill -QUIT "$nginx_pid" 2>/dev/null || true' QUIT
trap 'kill -TERM "$nginx_pid" 2>/dev/null || true' INT TERM
# A signal ends `wait` early; wait again until nginx itself is gone.
while :; do
  wait "$nginx_pid" || true
  kill -0 "$nginx_pid" 2>/dev/null || break
done
# The signal can hide the exit status of the loop's last `wait`; asking again returns it.
status=0
wait "$nginx_pid" || status=$?
wait "$logger_pid" || true
exit "$status"
