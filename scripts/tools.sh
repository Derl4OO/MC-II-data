#!/usr/bin/env bash
# Installs Ubuntu packages on a GitHub machine: bash scripts/tools.sh osmium-tool
# F-0867: apt-get update fails when any one source is down, even one we do not need (trial 49636355524:
# packages.microsoft.com 403 ended the second round of hr). The other sources are loaded anyway, so only a failed
# install counts, and that is tried three times.
set -u
for try in 1 2 3; do
  sudo apt-get update || echo "::warning::Některý zdroj balíčků neodpověděl, instalace se zkusí i tak."
  sudo apt-get install -y "$@" && exit 0
  [ "$try" = 3 ] || sleep "${TOOLS_WAIT:-30}"
done
echo "::error::Nepodařilo se nainstalovat: $*"
exit 1
