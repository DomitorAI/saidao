#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
source /opt/ros/jazzy/setup.bash
source /opt/ws/install/local_setup.bash
case "${1:---help}" in
  run|observe|check|judge|-*) exec python3 -m saidao "$@" ;;
  *) exec "$@" ;;
esac
