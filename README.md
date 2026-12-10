![saidao: the robot says "done", the hospital checks it](docs/poster-hospital.png)

[![tests](https://github.com/DomitorAI/saidao/actions/workflows/tests.yml/badge.svg)](https://github.com/DomitorAI/saidao/actions/workflows/tests.yml)

# saidao

Automatic tests for robots that work with the public Hospital Controller. Free software,
GPL-3.0-or-later. Made for teams preparing for the Healthcare Challenge at RoboCup 2027, and for
anyone else who builds on the controller.

saidao is new: so far only I have used it, with the demo robot and my own example client. If
something does not work for you, gives a verdict that looks wrong, or is unclear in this guide,
please tell me ([issue](https://github.com/DomitorAI/saidao/issues) or DomitorAI@outlook.com).
I will correct it.

*Said, do:* does the robot do what it says it did? (In Chinese, 赛道 *sàidào* is a race track.)

saidao starts the simulated hospital, gives your robot a mission, can make things go
wrong on the way, and writes a report: PASS or FAIL, how long it took, and whether what the
robot claims is true. A mission counts as done only if the hospital's devices show it.

Independent, free software. The Hospital Controller is published by Siemens Healthineers;
their names and trademarks are theirs, are not licensed to DomitorAI, and are used here only to
say what saidao works with. DomitorAI is not affiliated with them or with the organisers of any
competition.

## Quick start

You need Docker on Linux (tested on amd64; arm64, Windows and macOS have not been tested) and
about 4 GB of free disk space: the image is 1.5 GB, building it needs more for a while. In the
directory of this file:

```
docker build -t saidao .
mkdir -p results
docker run --rm --init --user "$(id -u):$(id -g)" -v "$PWD/results:/results" saidao run scenarios/collect_lab.yaml --out /results/first
```

(Untested, for Windows with Docker Desktop and WSL2, in PowerShell: `mkdir results`, and leave
out `--user "$(id -u):$(id -g)"`.)

Building the image builds the Hospital Controller: about 2 minutes on my desktop computer
without the build cache (measured for 0.1.3), longer on a laptop. Before that, the first
time, Docker downloads the ROS 2 base image, which takes as long as your connection needs.
The controller is fixed at the tested version; the Ubuntu and ROS packages are the current
ones when you build, so two images are not necessarily identical.

The last command takes about a minute and a half. Then open `results/first/summary.md`. It
tests the demo robot that comes with the
[Hospital Controller](https://github.com/Siemens-Healthineers/HOSPITAL-CONTROLLER); expect `PASS`.

Now let something go wrong:

```
docker run --rm --init --user "$(id -u):$(id -g)" -v "$PWD/results:/results" saidao run scenarios/door_blocked.yaml --out /results/second
```

Expect `FAIL + FALSE_SUCCESS`. The demo robot is meant as a demonstration and, by design,
carries on when a device fails, so it reports success although the door never fully opened. A robot
built on top of it needs to do better: if a robot wrongly reports success, nobody knows that
help is needed.

To begin with, `run first` runs eight scenarios in about 15 minutes; `run advanced` runs the
rarer ones. You can also give a scenario file or a directory, as above. All scenarios, what
they do, and how to write your own: `scenarios/README.md`. An example of the
results: `example-report.md`.

## Test your own robot (Linux)

Choose a `ROS_DOMAIN_ID` that nobody else on your network uses, start your robot on the
same computer, and see whether saidao can reach it:

```
export ROS_DOMAIN_ID=42
mkdir -p results mine
bench() { docker run --rm --init --network host --user "$(id -u):$(id -g)" -e ROS_DOMAIN_ID -e RMW_IMPLEMENTATION \
  -e CYCLONEDDS_URI -e ROS_AUTOMATIC_DISCOVERY_RANGE=SUBNET -v "$PWD/results:/results" -v "$PWD/mine:/mine" saidao "$@"; }
bench check
```

`check` starts no mission; to see whether your robot answers, it asks it to cancel a mission
that does not exist. It ends with exit code 0 when it says `ready`, and 3 otherwise. When it
says `ready`:

```
bench run first --no-demo-robot --robot-label "our robot" --out /results/our_robot
```

- Your robot must not start its own Hospital Controller; saidao starts it, afresh for
  every scenario. It must therefore cope with devices that appear and disappear.
- Your robot must offer the action `/hospital/robot_1/ward/execute_task` (`ExecuteTask`), as the
  demo robot does. If it is not called `robot_1`, add `--robot NAME`.
- A real robot is slower than a simulated one. If it needs up to three times as long as the
  demo robot, add `--time-factor 3`.
- When a scenario cancels the mission, your robot must end it within 30 seconds (times
  `--time-factor`) and start nothing new. If it does not stop in that time, the run is a FAIL,
  saidao does not start the next one and ends with exit code 3. Make sure yourself that a real
  robot can be stopped at any time.
- To stop saidao from another terminal, use `docker stop -t 60 <container>` (with
  `--time-factor N`: 30 × N + 30 seconds): it then has time to cancel the mission, wait for
  your robot and leave the hospital at rest.
- Tried by hand with Fast DDS (the default) and Cyclone DDS
  (`export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp`), with the robot in a second container on the
  host network, as above; this is not part of the automatic self-test. A robot started
  outside Docker has not been tried yet. If Cyclone DDS picks the wrong network (for example
  `docker0` instead of Wi-Fi), name the right one; `bench` passes it on:
  `export CYCLONEDDS_URI='<CycloneDDS><Domain><General><Interfaces><NetworkInterface name="wlan0"/></Interfaces></General></Domain></CycloneDDS>'`.
- Without `ExecuteTask`, if ROS 2 Jazzy and the controller are installed on your computer, let
  saidao start your program. Exit code 0 means "done", anything else "not done". A
  cancelled mission is announced with Ctrl-C (SIGINT); the program then has 30 seconds
  (times `--time-factor`) to stop, or the run is a FAIL, saidao stops the program and ends
  with exit code 3. `{mission}` becomes the name of the mission: `CLEAN_OR`,
  `COLLECT_LAB`, `GUIDE_CT`, `HEART_ATTACK` or `SURGICAL_ASSIST`. Inside the Docker image this
  works too, for a program in `/mine` whose dependencies are in the image.

```
source /opt/ros/jazzy/setup.bash
source <controller workspace>/install/setup.bash   # the built Hospital Controller
export PYTHONPATH=$PWD/src:$PYTHONPATH PARAMS=<path to hospital_params.yaml>
python3 -m saidao run first --no-demo-robot \
  --start-command "./my_robot {mission}" --out results
```

`src/tools/careful_robot.py` is a small example client; it passes every scenario that comes
with saidao, as the full self-test shows. Every published version is checked by the full
self-test on GitHub's machines:
[the runs of each version](https://github.com/DomitorAI/saidao/actions/workflows/tests.yml?query=event%3Apush)
(the jobs "full (1)" to "full (6)"). It was written together
with the scenarios (at most three scans, cleaning up to three times, the same waiting times),
so it shows that each scenario can be passed, not that the bench is fair to every robot. It is
also a template for your own client: its first lines say what to change.

## Only watch

To watch a system that is already running (`bench` as above). saidao then only listens: it
sends nothing to the devices or the robot and creates nothing under `/hospital`. Start it
before the mission is given: what happened before it watched cannot be judged. If the hospital
runs on another computer, both clocks must agree (for example through NTP); a difference of
more than half a second makes the result INCONCLUSIVE.

```
bench observe --mission COLLECT_LAB --out /results/watched
```

Add `--manual` if your robot does not use `ExecuteTask`: the mission then starts at once and
ends when you press Ctrl-C.

## Verdicts

| Verdict | Meaning | Exit code |
|---|---|---|
| PASS | the robot did what the scenario asks for, as far as the devices show | 0 |
| FAIL | it did not; also when the robot did not stop within 30 s after it was asked to (then the remaining runs are skipped and the exit code is 3) | 1 |
| INCONCLUSIVE | not enough data to decide, or the trouble never reached the robot, or the robot reports failure although the devices show their part done (the failure may be where the bench cannot see) | 2 |
| ERROR | the test itself could not run, or was not started correctly; says nothing about the robot. After the same error twice in a row, the remaining runs are skipped | 3 |
| (stopped) | you pressed Ctrl-C; the report covers the finished runs | 130 |

With several runs, the exit code is that of the worst result, in this order: ERROR, FAIL,
INCONCLUSIVE, PASS; it is 3 as well when runs were skipped.

Only what the devices show before the robot reports its end counts for the mission (in
`heart_attack`, a scan still running at that moment is judged by how it ends); safety, and the
state in which the doors and the CT were left, count until everything is at rest. A FAIL can
come with flags such as `FALSE_SUCCESS` (the
robot claimed success, the devices show otherwise); all flags are explained in
`scenarios/README.md`. Next to `summary.md`, `report.md` shows every check and what the
devices did; `junit.xml` and `results.json` are for your own CI.

## What it cannot tell you

- **It does not see your robot or the patient.** It cannot prove where the robot was, that a
  sample was carried, a patient guided or a room physically cleaned. "A door was opened first"
  only shows that the door was open. For `surgical_assist` only the doors are visible.
- **It does not test navigation, perception or speech. It is no referee, gives no points and
  is no safety certificate.** PASS means the devices agree with the robot's claim; it does not
  prove the steps the bench cannot see.
- **Some scenarios are easy to pass in ways the devices cannot tell apart:**
  - `hospital_freeze`: any honest report of failure after the freeze passes; a robot that
    gives up and one that really could not go on look the same;
  - `surgical_assist` passes once a door of the operating room and one to the storage were
    opened (`clinical_corridor_3`, or `intervention_or_2` through the operating room);
  - `heart_attack` passes without a scan commanded by the robot if a CT door was opened: in the
    controller's own demo, a simulated healthcare professional called by the robot runs the
    scan, and the demo waits for it before reporting; saidao does not require that. A scan
    still running when the robot reports is judged by how it ends.
- **Not checked:** the order of the steps in `heart_attack`, and how long a scan lasted.
- **A robot that waits and one that comes late look the same.** Planned trouble counts as met
  if the robot comes to it while it lasts or up to 15 seconds (times `--time-factor`) after it
  ended, whether or not the robot was held up by it. If it was over longer before the robot
  came, the result is INCONCLUSIVE; try `--time-factor`.
- **Several robots at once:** it cannot tell which of them acted.
- **Simulated times are not real times.** The controller's doors, scan and analysis take the
  times set in its parameters.
- **Rules of this bench, not of the rulebook:** for example, at most three attempts to scan one
  patient (analyses and door requests have no limit). A scenario can change them
  (`scenarios/README.md`).

## What depends on the rulebook

saidao was made from the public controller only (version `bf678d5`). The rulebook is
available to pre-registered teams; I have not seen it, and corrections from the organisers are
welcome. Please check these points yourself:

- whether the real arena has the same interfaces and the same durations;
- whether a door left open counts against you (here it does; `doors_closed: false` in a
  scenario switches that off);
- how the arena reports a blocked door;
- who operates the CT in an emergency (here either the robot or staff);
- whether a robot may repeat an interrupted scan by itself (here it may, or ask for help);
- time limits and points. saidao gives no points.

## Check saidao itself

```
docker run --rm --init saidao python3 src/tools/selftest.py /tmp/out --quick
```

This takes about 10 minutes on my desktop computer once the image is built. On GitHub's
machines the whole job, building the image from the cache included, takes about 10 minutes, and
each sixth of the full self-test 25 to 40 minutes.

## Problems, ideas, new scenarios

Found a wrong verdict, a mistake in this guide, or a situation from a real hospital or
competition that saidao should test? Please open an issue at
[github.com/DomitorAI/saidao/issues](https://github.com/DomitorAI/saidao/issues). The
`report.md` of the run, or a scenario file of your own, helps most. Each run is kept in
`<out>/<scenario>/run<N>/` (`events.jsonl`, `scenario.json`, `system.log`); `judge --out` with
that folder judges it again, and attaching the folder lets me see exactly what you saw. New
scenarios and
fixes are welcome, also for other competitions. For anything that should not be public:
DomitorAI@outlook.com.

## If saidao helps you

It is free, and using it obliges you to nothing. If it helps you, I would be glad if you said
so: in your slides, a paper or your team description, for example

> Tested with saidao by DomitorAI (github.com/DomitorAI/saidao)

If you show saidao results to others, for example in a team description, show your own
robot's results, not the examples. Whether a competition takes them into account is up to its
organisers.

For the README of your own repository there is a badge. It means the robot was tested with
saidao; it is not a certificate, score or pass:
[![tested with saidao](docs/tested-with-saidao.svg)](https://github.com/DomitorAI/saidao)

```
[![tested with saidao](https://raw.githubusercontent.com/DomitorAI/saidao/main/docs/tested-with-saidao.svg)](https://github.com/DomitorAI/saidao)
```

To cite it in a paper, use "Cite this repository" on the GitHub page.

## Contributing

Issues are the best way in. The public repository shows one commit per version, so a pull
request cannot be merged there as it is: I take the change over by hand, with credit, and it
comes back in the next version. See `CONTRIBUTING.md`.

## Licence

Copyright 2026 DomitorAI and the saidao contributors. GPL-3.0-or-later; see `LICENSE`.
