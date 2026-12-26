#!/usr/bin/env zsh
# -*- mode: zsh; sh-indentation: 2; indent-tabs-mode: nil; sh-basic-offset: 2; -*-
# vim: ft=zsh sw=2 ts=2 et

# evalcache
#---------------------------------------------
if (( $+functions[_evalcache] )); then
  export ZSH_EVALCACHE_DIR="${XDG_CACHE_HOME:-${HOME}/.cache}/.zsh-evalcache"
fi

# Bat
#---------------------------------------------
if (( $+commands[bat] )); then
  alias cat="bat -p"
  export MANPAGER="bat"
  export MANROFFOPT='-c'
  export BAT_THEME="base16"
fi

# Eza
#---------------------------------------------
if (( $+commands[eza] )); then
  # --hyperlink defaults to "auto", which eza 0.23 does not honour even on a
  # tty. Force it when writing to a terminal, and keep it off when piping so
  # escapes don't leak into `ls | xargs` etc.
  # (Named __eza_ls: defining a function called `ls` trips zsh's alias
  #  expansion when another file has already aliased it.)
  __eza_ls() {
    if [[ -t 1 ]]; then
      eza --color=auto --no-filesize --no-time --git --hyperlink=always "$@"
    else
      eza --color=never --no-filesize --no-time --git "$@"
    fi
  }
  alias ls='__eza_ls'
  alias ll='ls -l'
  alias la="ll -a"
  alias lt="ll --tree --level=2"
  export FZF_ALT_C_OPTS="--preview 'eza --tree --color=always {} | head -200'"
else
  alias ls="ls --color=auto"
  alias ll="ls -l -go"
  alias la="ll -a"
  alias lrth="ll -rth"
  alias larth="la -rth"
fi

# Zoxide
#---------------------------------------------
if (( $+commands[zoxide] )); then
  alias cd="z"
  evalcache 'zoxide'
fi

# Neovim
# ---------------------------------------------
if (( $+commands[nvim])); then
  export EDITOR=nvim
  alias vim="nvim"
  alias vi="nvim"
  alias v="nvim"
fi

# FZF
# ---------------------------------------------
if (( $+commands[fzf] )); then
  export FZF_DEFAULT_OPTS="$FZF_DEFAULT_OPTS \
    --highlight-line \
    --info=inline-right \
    --ansi \
    --layout=reverse \
    --border=none \
  "

  evalcache 'fzf'
fi

# Zed
# ---------------------------------------------
if (( $+commands[zeditor] )); then
  alias zed="zeditor"
fi

# UV completions are autoloaded from $ZDOTDIR/completions/_uv

# Mise
# ---------------------------------------------
if (( $+commands[mise] )); then
  evalcache 'mise'
fi

# GCLOUD
# ---------------------------------------------
if (( $+commands[gcloud] )) && [[ -f "${XDG_CONFIG_HOME}/gcloud/application_default_credentials.json" ]]; then
  export GOOGLE_APPLICATION_CREDENTIALS="${XDG_CONFIG_HOME}/gcloud/application_default_credentials.json"
  export GOOGLE_CLOUD_PROJECT="Personal"
  export VERTEX_AI="global"
fi

if (( $+commands[warp] )); then
  function wssh {
      local host=$(warp connect --select 2>/dev/null)
      if [ -n "$host" ]; then
          command ssh "$host" "$@"
      fi
  }
fi


# npm global prefix — set explicitly instead of running `npm config get prefix`
# at startup. That command errors with "prefix cannot be changed from project
# config" whenever the cwd is the dotfiles repo (its .npmrc is read as a
# project config), and its stderr breaks p10k's instant prompt.
export NPM_CONFIG_PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}/npm-packages"
export PATH="$PATH:${NPM_CONFIG_PREFIX}/bin"
