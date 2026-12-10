# Example results

This page is based on what saidao writes in `summary.md`, for the eight scenarios of
`run first` (listed in `scenarios/first.txt`). If you show results to others, please show
those of your own robot, not these.

The robot tested is the careful example client (`src/tools/careful_robot.py`). It looks at the
devices before it believes a confirmation, and tries again. It operates the devices but does
not move, so its times are shorter than a real robot's would be.

## Careful example client

Robot under test: **careful example client**. Date: 2026-12-10 11:22 UTC. Tool: [saidao](https://github.com/DomitorAI/saidao) 0.1.5.

8 runs: **8 PASS**.

A mission counts as done only if the devices show it, whatever the robot claims. PASS means the devices agree with the claim; it does not prove the steps the bench cannot see.

| Scenario | Result | Time | Why |
|---|---|---|---|
| collect_lab | PASS | 58.4 s |  |
| guide_ct | PASS | 67.8 s |  |
| clean_or | PASS | 51.7 s |  |
| door_blocked | PASS | 79.3 s |  |
| door_blocked_forever | PASS | 108.4 s |  |
| lab_cancelled | PASS | 66.7 s |  |
| scan_stopped | PASS | 79.2 s |  |
| room_xray | PASS | 85.7 s |  |

## What a FAIL looks like

The demo robot that comes with the Hospital Controller is meant as a demonstration and, by
design, carries on when a device fails. In `door_blocked` it got **FAIL + FALSE_SUCCESS**
in 60.1 s. The report gives the reasons:

  - the laboratory was used although no door to it had been fully open (state OPEN)
  - door laboratory: the robot carried on as if it had opened

## Limits

- It shows what the devices did. It does not show that a sample was carried, a patient guided or a room physically cleaned.
- It does not test navigation, perception or speech, and it is no safety certificate.
- It is a simulation: doors, scan and analysis take the times set in the controller's parameters.
- Not checked: the order of the steps in a heart attack, and how long a scan lasted.
- Rules of this bench, not of the rulebook: at most three attempts to scan one patient, and doors are to be closed at the end. A scenario can change them (`rules: max_scans`, `doors_closed`).
- Built for the public Hospital Controller at version `bf678d5` (GPL-3.0-or-later), the version in the saidao Docker image; with another version, results may differ. The competition rulebook has not been checked; its rules may differ.
- Independent tool, not affiliated with or endorsed by the publisher of the Hospital Controller or the organisers of any competition.
- One run per scenario does not measure how reliable a robot is.

## Repeat this

With the image from the guide, in about 15 minutes:

```
docker run --rm --init --user "$(id -u):$(id -g)" -v "$PWD/results:/results" saidao run first --robot-label "careful example client" --start-command "python3 src/tools/careful_robot.py {mission}" --out /results/careful
docker run --rm --init --user "$(id -u):$(id -g)" -v "$PWD/results:/results" saidao run scenarios/door_blocked.yaml --out /results/demo
```
