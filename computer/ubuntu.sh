#!/usr/bin/env bash
# Make a plain Ubuntu machine (24.04 or 26.04) ready for a TigerHarness
# helper or team: git, gh, uv with a Python, Claude Code and what its sandbox
# needs, tmux, and a normal user to work as. It holds no secret and asks
# nothing; the sign-ins stay with a person, and it says how at the end.
#
#   sudo bash ubuntu.sh [--role helper|team] [--user NAME]
#                       [--packages "PKG PKG"] [--again]
#
# The same file works in a virtual machine on a Mac (lima.yaml beside it), as
# a cloud machine's startup script (kept under AWS's 16 KB for that), and on
# any Ubuntu machine. Run again on a machine that is set up, it only checks that
# Claude Code's sandbox still starts. --again does every step again, but updates
# neither uv, Claude Code nor tigerharness.
# docs/add-a-computer.md has the steps around it.
set -Eeuo pipefail

PROJECT=DingyuZhou/TigerHarness
STATE=/var/lib/tigerharness-computer
LOG=/var/log/tigerharness-computer.log
SELF=/usr/local/bin/computer-setup

role=helper user=tiger packages='' again='' step='starting'

say() { printf '%s\n' "$*"; }
stop() { say "computer-setup: $*" >&2; exit 2; }

# The first boot of a machine shares apt with the system's own updates, and
# networks drop: five tries, then the step has failed.
try() {
  local n
  for n in 1 2 3 4 5; do
    "$@" && return 0
    [ "$n" = 5 ] && return 1
    say "That did not work (try $n of 5). Again in $((n * 5)) seconds."
    sleep $((n * 5))
  done
}

fetch() { try curl -fsSL --connect-timeout 20 --max-time 600 -o "$2" "$1"; }

apt_get() {
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 apt-get \
    -o DPkg::Lock::Timeout=600 -o APT::Update::Error-Mode=any "$@"
}

# Run a command as the user the helper or team works as, in its home folder.
as_user() {
  (cd "$home" && exec runuser -u "$user" -- env -u SUDO_USER -u SUDO_UID \
    -u SUDO_GID -u SUDO_COMMAND HOME="$home" USER="$user" LOGNAME="$user" \
    PATH="$home/.local/bin:/usr/local/bin:/usr/bin:/bin" "$@")
}

begin() {
  step=$1
  printf 'running %s\n' "$step" > "$STATE/state"
  say "== $step"
}

failed() {
  local code=$?
  trap - ERR
  printf 'failed %s\n' "$step" > "$STATE/state"
  say ""
  say "SETUP DID NOT FINISH. It stopped at: $step."
  say "What went wrong is in the lines above, and in $LOG."
  say "Once that is mended (often the network was away), run it again:"
  say "  $(rerun)"
  exit "$code"
}

rerun() {
  printf 'sudo computer-setup --role %q --user %q' "$role" "$user"
  [ -z "$packages" ] || printf ' --packages %q' "$packages"
}

# What this machine was set up from: this file, and the options.
version() { { cat "$SELF"; printf '%s\n' "$role" "$user" "$packages"; } | sha256sum; }

# What Claude Code's sandbox does to start a command: bubblewrap makes a
# namespace, and a program in it makes one of its own. Ubuntu forbids the
# first (24.04) or the second (26.04) until allow_sandbox has run.
sandbox_starts() {
  as_user bwrap --new-session --die-with-parent --unshare-user --unshare-net \
    --unshare-pid --ro-bind / / --dev /dev --proc /proc \
    unshare --user --map-root-user --pid --fork true
}

install_packages() {
  local extra
  read -ra extra <<< "$packages"
  apt_get update && apt_get install -y ca-certificates curl git bubblewrap \
    socat tmux "${extra[@]}" && return 0
  # A machine switched off while apt was at work: finish that, for the next try.
  DEBIAN_FRONTEND=noninteractive dpkg --configure -a || :
  return 1
}

# GitHub's own packages: Ubuntu's gh is too old for GitHub's API.
install_gh() {
  install -d -m 755 /etc/apt/keyrings
  fetch https://cli.github.com/packages/githubcli-archive-keyring.gpg "$tmp/gh.gpg"
  install -m 644 "$tmp/gh.gpg" /etc/apt/keyrings/githubcli-archive-keyring.gpg
  printf 'deb [arch=%s signed-by=%s] https://cli.github.com/packages stable main\n' \
    "$(dpkg --print-architecture)" \
    /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    > /etc/apt/sources.list.d/github-cli.list
  try apt_get update
  try apt_get install -y gh
}

make_user() {
  id -u "$user" > /dev/null 2>&1 || useradd --create-home --shell /bin/bash "$user"
  home=$(getent passwd "$user" | cut -d: -f6)
  # Its programs go on when nobody is signed in, a helper in tmux too.
  loginctl enable-linger "$user"
}

# Claude Code's documented AppArmor profile for bubblewrap. Ubuntu 26.04 ships
# one of its own by the same name that takes from bubblewrap's child what the
# sandbox needs (anthropics/claude-code issue 43454): that one is switched
# off, the way Ubuntu has for it, so that it stays off after an update.
allow_sandbox() {
  [ -d /sys/kernel/security/apparmor ] && [ -d /etc/apparmor.d ] || return 0
  local theirs=/etc/apparmor.d/bwrap-userns-restrict
  install -d /etc/apparmor.d/disable
  ln -sfn "$theirs" /etc/apparmor.d/disable/bwrap-userns-restrict
  if grep -q '^unpriv_bwrap ' /sys/kernel/security/apparmor/profiles; then
    apparmor_parser --remove "$theirs"
  fi
  cat > /etc/apparmor.d/bwrap << 'EOF'
abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/bwrap>
}
EOF
  apparmor_parser --replace /etc/apparmor.d/bwrap
}

# A virtual machine's clock stops while a Mac sleeps: look often.
keep_time() {
  [ -f /etc/systemd/timesyncd.conf ] || return 0
  install -d /etc/systemd/timesyncd.conf.d
  printf '[Time]\nPollIntervalMaxSec=256\n' \
    > /etc/systemd/timesyncd.conf.d/tigerharness-computer.conf
  systemctl try-restart systemd-timesyncd.service
}

# Both installers go into the user's ~/.local/bin and check their downloads.
install_tools() {
  if [ ! -x "$home/.local/bin/uv" ]; then
    fetch https://astral.sh/uv/install.sh "$tmp/uv.sh"
    try as_user env UV_NO_MODIFY_PATH=1 sh "$tmp/uv.sh"
  fi
  try as_user uv python install 3.13
  if [ ! -x "$home/.local/bin/claude" ]; then
    fetch https://claude.ai/install.sh "$tmp/claude.sh"
    try as_user bash "$tmp/claude.sh"
  fi
  local from='>=0.8'  # the release
  [ "$role" = team ] || from=" @ git+https://github.com/$PROJECT@develop"
  [ -x "$home/.local/bin/tigerharness" ] || try as_user uv tool install \
    --no-config --reinstall "tigerharness[all]$from"
}

# A helper's two commands. (A team's, team-connect, does not fit.)
install_helper_commands() {
  cat > "$tmp/helper-connect" << 'EOF'
#!/usr/bin/env bash
# helper-connect NAME [--repo OWNER/NAME --trust LOGIN --base BRANCH]
#                     [other options of `tigerharness helper setup`]
# Steps 1 to 3 of docs/add-a-computer.md: the two sign-ins, the fork and its
# clone, and the helper's setup. Stopped halfway, run it again. Run once it is
# connected, it does the helper's setup (step 3) again, with what you add.
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH" GH_CONFIG_DIR="$HOME/.config/gh-helper"
stop() { printf 'helper-connect: %s\n' "$*" >&2; exit 2; }
name=${1:-}
[[ $name =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ && ! ${name,,} =~ ^(any|lead)$ ]] ||
  stop "give the helper a name first, such as: helper-connect Kim
(not any or lead: those mean something in a work order)"
shift
repo=DingyuZhou/TigerHarness trust='' base='' more=()
while [ $# -gt 0 ]; do
  case $1 in
    --repo | --trust | --base) [ $# -gt 1 ] || stop "$1 needs a value"
      printf -v "${1#--}" %s "$2"; shift 2 ;;
    *) more+=("$1"); shift ;;
  esac
done
[ -t 0 ] || stop "run it in a terminal: it asks you things"
[ "$repo" != DingyuZhou/TigerHarness ] || base=${base:-develop}
trust=${trust:-${repo%%/*}}
dir=$HOME/${repo#*/}
trusted=$HOME/.config/tigerharness/projects/${repo,,}/helper.json
if ! claude auth status > /dev/null 2>&1; then
  echo "== Sign in to Claude, with the plan this helper uses"
  claude auth login
fi
if ! gh auth status --hostname github.com > /dev/null 2>&1; then
  echo "== Sign in to GitHub as the helper's own account, not yours"
  echo "Open https://github.com/login/device in a private window of a browser on"
  echo "any computer."
  # An expiring sign-in lasts eight hours, and the helper's sandboxed session
  # cannot write the next one. No prompt: git's sign-in is set below.
  GH_PROMPT_DISABLED=1 gh auth login --hostname github.com --web \
    --git-protocol https --insecure-storage --no-expiring --clipboard=false \
    --scopes workflow
fi
login=$(gh api user --jq .login)
can_write=$(gh api "repos/$repo" --jq .permissions.push)
if [ "$can_write" != false ]; then
  rm -f "$GH_CONFIG_DIR/hosts.yml"
  stop "$login can write to $repo, and a helper's account must not. That
sign-in is gone from this computer. Run this again with another account."
fi
base=${base:-$(gh api "repos/$repo" --jq .default_branch)}
# Not once it is connected: git runs in this clone what a session may have
# written there (the page's step 2).
if [ ! -e "$trusted" ]; then
  echo "== The fork and its clone"
  cd "$HOME"
  [ -d "$dir/.git" ] || gh repo fork "$repo" --clone
  cd "$dir"
  git remote get-url upstream > /dev/null 2>&1 ||
    git remote add upstream "https://github.com/$repo.git"
  git fetch upstream
  git switch -C "$base" "refs/remotes/upstream/$base"
  helper=credential.https://github.com.helper
  git config --replace-all $helper ''
  git config --add $helper \
    '!GH_CONFIG_DIR="$HOME/.config/gh-helper" gh auth git-credential'
  git config user.name "$login"
  git config user.email \
    "$(gh api user --jq '"\(.id)+\(.login)@users.noreply.github.com"')"
  mkdir -p .claude
  [ -e .claude/settings.local.json ] ||
    printf '{"env": {"GH_CONFIG_DIR": "%s"}}\n' "$GH_CONFIG_DIR" \
      > .claude/settings.local.json
fi
cd "$dir"
echo "== The helper's setup"
tigerharness helper setup --repo "$repo" --name "$name" --trust "$trust" \
  --base "$base" "${more[@]}"
grep -q '"login": "own"' "$trusted" || stop "NOT CONNECTED YET. The first question
asks whether this machine is the helper's alone: only with a y does the helper
look for work. Run this again."
up=helper-up
[ "$dir" = "$HOME/TigerHarness" ] || up+=" $dir"
cat << DONE

Connected. Two things are left:
  1. On the lead's computer, in the team's folder:
       tigerharness helpers add $name --account $login --repo $repo
  2. Here:
       $up
DONE
EOF
  cat > "$tmp/helper-up" << 'EOF'
#!/usr/bin/env bash
# helper-up [--ask] [FOLDER]: open the helper, or start it when it does not run.
# It runs in tmux: Ctrl-b, then d, leaves it running, and so does closing the
# window. --ask starts it without Claude Code's auto mode.
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
mode='--permission-mode auto'
[ "${1:-}" != --ask ] || { mode=''; shift; }
dir=$(realpath -m "${1:-$HOME/TigerHarness}")
[ -d "$dir" ] || { echo "helper-up: no folder $dir: run helper-connect first" >&2; exit 2; }
# A terminal newer than Ubuntu's list of them (Ghostty, kitty) stops tmux.
infocmp "${TERM:-}" > /dev/null 2>&1 || export TERM=xterm-256color
start="tigerharness helper start $mode 'start the helper loop' ||
  read -rp 'The helper ended with an error, above. Enter closes this. '"
session=$(basename "$dir" | tr -c '[:alnum:]\n' _)
exec tmux -u new-session -A -s "$session" -c "$dir" "$start"
EOF
  install -m 755 "$tmp/helper-connect" "$tmp/helper-up" /usr/local/bin/
}

# What a person sees in a new terminal here. Before it, what the page's
# lines need: a team's timers after `sudo -iu`, the helper's GitHub sign-in, and
# a terminal's name that tmux knows.
install_greeting() {
  cat > /etc/profile.d/tigerharness-computer.sh << 'EOF'
[ ! -d "/run/user/$(id -u)" ] || export XDG_RUNTIME_DIR="/run/user/$(id -u)"
[ ! -d "$HOME/.config/gh-helper" ] || export GH_CONFIG_DIR="$HOME/.config/gh-helper"
infocmp > /dev/null 2>&1 || export TERM=xterm-256color
case $- in *i*) computer-setup --status || : ;; esac
EOF
}

status() {
  local state='' me
  [ ! -r "$STATE/state" ] || read -r state < "$STATE/state" || :
  # A run holds the lock: without it, "running" is a run that was cut off.
  if [ "${state%% *}" = running ] && flock -n -s "$STATE/lock" true; then
    state="failed ${state#* }"
  fi
  case $state in
    ready*) ;;
    running*) say "This computer is still being set up, at: ${state#* }."
      say "Look again in a few minutes: computer-setup --status"; return 1 ;;
    failed*) say "SETUP DID NOT FINISH. It stopped at: ${state#* }."
      say "Why is at the end of $LOG. To run it again:"
      say "  $(cat "$STATE/rerun")"; return 1 ;;
    *) say "This computer is not set up yet."; return 1 ;;
  esac
  read -r _ role user < "$STATE/state"
  me=$(id -un)
  say "This computer is ready for a $role."
  [ "$me" = "$user" ] || say "First become its user:  sudo -iu $user"
  if [ "$role" = team ]; then
    if compgen -G "$HOME/teams/*/configs/repos.yaml" > /dev/null; then
      say "Its team is on claude.ai/code. If not:  team-connect OWNER/PROJECT  again"
    else say "Make the team, for your project:  team-connect OWNER/PROJECT"; fi
  elif compgen -G "$HOME/.config/tigerharness/projects/*/*/helper.json" > /dev/null; then
    say "Open the helper:  helper-up   (Ctrl-b, then d, leaves it running)"
  else
    say "Connect it, with a name you choose for the helper:  helper-connect Kim"
    say "It asks you to sign in to Claude, then to GitHub as the helper's own account."
  fi
}

check() {
  local tool said
  for tool in git gh uv claude tigerharness; do
    said=$(as_user "$tool" --version | sed -n 1p)
    say "$tool: $said"
  done
  sandbox_starts || {
    say "Claude Code's sandbox cannot start here: bubblewrap may not make a"
    say "namespace. In a container that is expected: use a whole machine."
    return 1
  }
  say "Claude Code's sandbox can start."
}

setup() {
  trap failed ERR
  tmp=$(mktemp -d)
  chmod 755 "$tmp"
  trap 'rm -rf "$tmp"' EXIT
  say "$(date '+%F %T') computer-setup: role $role, user $user"
  if [ -z "$again" ] && cmp -s <(version) "$STATE/version"; then
    home=$(getent passwd "$user" | cut -d: -f6)
    if sandbox_starts; then
      printf 'ready %s %s\n' "$role" "$user" > "$STATE/state"
      say "This computer is set up already. (--again does every step again.)"
      return 0
    fi
    say "Claude Code's sandbox no longer starts here: every step again."
  fi
  rm -f "$STATE/version"
  install_greeting  # first: it also tells of a setup that stopped halfway
  begin "installing Ubuntu's packages"; try install_packages
  begin "installing GitHub's gh"; install_gh
  begin "making the user $user"; make_user
  begin "letting Claude Code's sandbox start"; allow_sandbox
  begin "keeping the clock right"; keep_time
  begin "installing uv, Python and Claude Code"; install_tools
  begin "installing the $role's commands"
  if [ "$role" = helper ]; then install_helper_commands; else
    fetch "https://raw.githubusercontent.com/$PROJECT/main/computer/team-connect" "$tmp/team-connect"
    install -m 755 "$tmp/team-connect" /usr/local/bin/
  fi
  begin "checking that it all works"; check
  version > "$STATE/version"
  printf 'ready %s %s\n' "$role" "$user" > "$STATE/state"
  say ""
  HOME=$home status
}

main() {
  while [ $# -gt 0 ]; do
    case $1 in
      --role | --user | --packages) [ $# -gt 1 ] || stop "$1 needs a value"
        printf -v "${1#--}" %s "$2"; shift 2 ;;
      --again) again=yes; shift ;;
      --status) status; exit ;;
      -h | --help) sed -n '2,/^set /{/^set /d;s/^# \{0,1\}//;p}' "$0"; exit ;;
      *) stop "unknown option $1 (--help lists them)" ;;
    esac
  done
  case $role in helper | team) ;; *) stop "--role is helper or team" ;; esac
  [[ $user =~ ^[a-z_][a-z0-9_-]{0,30}$ && $user != root ]] ||
    stop "--user is a normal user's name: small letters, digits, - and _"
  [[ $packages =~ ^[a-z0-9.+:\ -]*$ ]] ||
    stop "--packages is names of Ubuntu packages with spaces between"
  # shellcheck source=/dev/null
  [ "$(. /etc/os-release 2> /dev/null && echo "${ID:-}")" = ubuntu ] ||
    stop "this is not Ubuntu. The steps by hand are in docs/add-a-computer.md"
  [ "$(id -u)" = 0 ] || stop "run it as root: sudo bash $0"
  [ -f "$0" ] || stop "save it to a file first, then run it: sudo bash FILE"
  umask 022
  mkdir -p "$STATE"
  touch "$STATE/lock"
  exec 9< "$STATE/lock"
  flock -n 9 || { say "Another run is at work here: waiting for it."; flock 9; }
  [ "$0" -ef "$SELF" ] || install -m 755 "$0" "$SELF"
  rerun > "$STATE/rerun"
  # The lock is this shell's alone: a program setup starts must not keep it.
  setup 9<&- 2>&1 | tee -a "$LOG" 9<&-
}

main "$@"
