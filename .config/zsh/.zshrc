#!/usr/bin/env zsh
# -*- mode: zsh; sh-indentation: 2; indent-tabs-mode: nil; sh-basic-offset: 2; -*-
# vim: ft=zsh sw=2 ts=2 et

# Instant Prompt
# ---------------------------------------------
if [[ -r "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh" ]]; then
  source "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh"
fi

# Prompt Configuration (Must load before powerlevel10k theme)
# ---------------------------------------------
[[ ! -f "${ZDOTDIR}/.p10k.zsh" ]] || source "${ZDOTDIR}/.p10k.zsh"

# Configure ez-compinit caching
# ---------------------------------------------
zstyle ':plugin:ez-compinit' 'use-cache' 'yes'
zstyle ':plugin:ez-compinit' 'compstyle' 'zshzoo'

# Load Zap
#---------------------------------------------
[ -f "${XDG_DATA_HOME:-$HOME/.local/share}/zap/zap.zsh" ] \
    && source "${XDG_DATA_HOME:-$HOME/.local/share}/zap/zap.zsh"

# Plugins
#---------------------------------------------
plug "mattmc3/ez-compinit"
plug "Aloxaf/fzf-tab"
plug "mroth/evalcache"
plug "zap-zsh/supercharge"
plug "zsh-users/zsh-autosuggestions"
plug "zsh-users/zsh-syntax-highlighting"
plug "romkatv/powerlevel10k"

# Load evals, functions & commands
#---------------------------------------------
for z (${ZDOTDIR}/misc/**/*(N.)) plug $z

fpath=("${XDG_DATA_HOME}/zsh/site-functions/" "${ZDOTDIR:-$HOME}/completions" $fpath)

# Tidying User Path
# ---------------------------------------------
typeset -U path cdpath fpath manpath

# Completions
autoload -Uz bashcompinit zmv _warp
run-compinit
bashcompinit

# LLama CPP
if [ -d "/mnt/vol-1/workspace/llama.cpp/build/bin" ]; then
  export PATH="${PATH}:/mnt/vol-1/workspace/llama.cpp/build/bin"
fi

# >>> Magnitude CLI PATH >>>
case "$PATH" in
  "$HOME/.magnitude/bin"|"$HOME/.magnitude/bin":*) ;;
  *) export PATH="$HOME/.magnitude/bin:$PATH" ;;
esac
# <<< Magnitude CLI PATH <<<
