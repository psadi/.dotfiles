#!/bin/sh
# Set the Linux TTY palette from the active desktop look.
# ly's `bg` only colors the dialog box; the screen background is TTY color 0.
# This runs via `start_cmd` in config.ini, before ly takes over the VT.
if [ "${TERM:-linux}" = "linux" ]; then
    [ -r "$HOME/.config/look/look.env" ] && . "$HOME/.config/look/look.env"
    COLORS="${LOOK_PALETTE:-1f1f28 c34043 76946a c0a36e 7e9cd8 957fb8 6a9589 c8c093 727169 e46876 98bb6c e6c384 7fb4ca 957fb8 7aa89f dcd7ba}"

    i=0
    while [ "$i" -lt 16 ]; do
        printf '\033]P%x%s' "$i" "$(echo "$COLORS" | cut -d ' ' -f$((i + 1)))"
        i=$((i + 1))
    done

    clear
fi
