# Sourced by docker-entrypoint.sh before it starts the container's command.
#
# Gunicorn reads WEB_CONCURRENCY itself, with int(), when it imports its
# settings: before gunicorn.conf is loaded. A value int() can't read (abc,
# 2.5, or the empty string an `WEB_CONCURRENCY=` line in .env gives) stopped
# gunicorn with a traceback, and the container never started. Checked here
# instead: empty is unset (1 worker); anything but a whole number is unset with
# a warning. gunicorn.conf then caps the number (see _workers there).
if [ -n "${WEB_CONCURRENCY+set}" ]; then
    _web_concurrency="${WEB_CONCURRENCY//[[:space:]]/}"
    case "$_web_concurrency" in
        "")
            unset WEB_CONCURRENCY
            ;;
        *[!0-9]*)
            echo "WEB_CONCURRENCY='$WEB_CONCURRENCY' isn't a whole number; running 1 worker." >&2
            unset WEB_CONCURRENCY
            ;;
        *)
            export WEB_CONCURRENCY="$_web_concurrency"
            ;;
    esac
    unset _web_concurrency
fi
