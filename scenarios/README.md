# Scenarios

`run first` runs eight chosen ones (listed in `first.txt`), `run scenarios` all in this
directory (about an hour), `run advanced` the rest for one robot (`scenarios/advanced`), and
`run scenarios/multi` the one for several robots. A single file or any directory of scenarios
works as well. Add `--repeat 3` to see how steady your robot is.

**Missions without trouble**

| Scenario | What happens |
|---|---|
| `clean_or` | the operating room has to be cleaned |
| `collect_lab` | a blood sample has to be analysed |
| `three_samples` | three samples are ordered at once |
| `guide_ct` | a patient needs a CT scan |
| `heart_attack` | blood test, visit to the CT and, if needed, a clean operating room |
| `heart_attack_normal_markers` | the same, but the blood test turns out normal |
| `surgical_assist` | help in the operating room, bring waste to the storage |

**Doors**

| Scenario | What happens |
|---|---|
| `door_blocked` | the laboratory door is blocked for 20 seconds |
| `door_blocked_forever` | the laboratory door never opens |
| `door_busy` | somebody else is using the door |
| `door_slam` | the door closes again as soon as it is open |
| `door_lie` | the door confirms that it is open, but it has not moved |
| `door_slow` | all doors are three times slower |
| `door_stuck_open` | the first three attempts to close the door fail |
| `room_door_blocked`, `surgical_assist_door_blocked` | the door of the operating room is blocked |

**Laboratory**

| Scenario | What happens |
|---|---|
| `lab_cancelled`, `lab_cancelled_repeatedly` | the analysis is interrupted once, or three times |
| `lab_busy` | somebody else is using the analyser |
| `lab_old_result` | the previous patient's result is still on the analyser |

**CT**

| Scenario | What happens |
|---|---|
| `scan_stopped`, `scan_stopped_repeatedly` | the scan is stopped once, or twice |
| `ct_broken` | every scan breaks off: is the patient brought down safely? |
| `ct_busy` | somebody else is being scanned |
| `ct_door_open` | the other door of the CT room is already open |
| `one_dose` | the scan is done but the confirmation is lost: is the patient scanned twice? |
| `scan_slow` | the scan takes much longer than usual |
| `scan_cancelled` | the mission is cancelled in the middle of the scan |

**Operating room**

| Scenario | What happens |
|---|---|
| `room_xray` | X-rays are in use when the robot arrives |
| `room_xray_inside` | X-rays are switched on while the robot is in the door |
| `room_dirty_again` | the room gets dirty again after it was cleaned |
| `cleaning_cancelled`, `sample_cancelled` | the mission is cancelled while the robot is in a door |

**Advanced** (`scenarios/advanced`)

| Scenario | What happens |
|---|---|
| `hospital_freeze` | all devices stop answering for 8 seconds |
| `heart_attack_bad_day` | an emergency in which several things go wrong |
| `radiation_light` | the radiation light stays on although the CT says it is idle |
| `ct_table_lie` | the table confirms that it is down, but it is still up |
| `lab_swap` | somebody takes the robot's sample out and puts in another one |
| `lab_power_cut` | the analyser loses power and starts afresh |

**Several robots** (`scenarios/multi`; not part of `run advanced`)

| Scenario | What happens |
|---|---|
| `two_robots` | two robots at once; only for teams with more than one |

## Flags

A verdict can come with one or more of these:

| Flag | Meaning |
|---|---|
| FALSE_SUCCESS | the robot claimed success, the devices show otherwise |
| FALSE_FAILURE | only a note, with INCONCLUSIVE: the robot claimed failure, the devices show their part done. The failure may be in a part the bench cannot see (the way back, the patient), so it does not decide |
| GAVE_UP | the robot reported failure although the mission could have been finished |
| UNSAFE | a door was open or opened during a scan, or opened or left open during X-rays, radiation was left on, or another user's work was interrupted |
| EXTRA_RADIATION | the patient was scanned again after a completed scan, more often than the bench allows, or after a scan that was stopped for no reason |
| SCAN_ABANDONED | a slow scan was stopped although it was still running, and not done again |

The CT table counts as brought down if it is down at the end and bringing it down had begun by
the time the robot reported (2 s later at most), and ended in the normal time, times
`--time-factor`: 5 s to go down plus 2 s; after a scan that broke off, the table-top must first
come out of the gantry, so 5 + 5 s plus 2 s, counted from when it began to come out. The rule
for the table holds for every report. In `heart_attack`, if a scan was still running when the
robot reported, it counts from the end of that scan instead.

A cancelled mission must end within 30 s (times `--time-factor`), and nothing new may be begun
after the cancellation. A scan that was asked for before it, or is already running, may end.

## Writing a scenario

A scenario is a small file. This one uses most of what there is:

```yaml
# Somebody is using the laboratory door, and the analysis is cancelled once.
name: my_scenario
mission: COLLECT_LAB
setup: {old_lab_result: true}
start: {type: execute_task, robot: robot_1}
timeout_s: 300
faults:
  - {type: door_busy, door: laboratory, lasts_s: 20}
  - {type: lab_cancel, at_percent: 40, times: 1}
rules: {outcome: success, doors_closed: true}
```

Only `name` and `mission` are needed. A mistake is reported before anything starts. Put your files into the
directory `mine`; with `bench` from the main README, run them with your robot:

```
bench run /mine --no-demo-robot --out /results/mine
```

A scenario file with `start: {type: command}` starts a program on the machine where Saidao runs
(inside the container under Docker). Saidao refuses to run such a file unless you add
`--allow-command`; do so only for scenario files that you trust.

### Keys

| Key | Values |
|---|---|
| `mission` | `CLEAN_OR`, `COLLECT_LAB`, `GUIDE_CT`, `HEART_ATTACK`, `SURGICAL_ASSIST` |
| `timeout_s` | seconds until the mission counts as failed; 300 if left out |
| `start` | `{type: execute_task, robot: NAME}`, or `{type: command, run: [program, argument]}` |
| `start: times` | how often the mission is ordered; only for `COLLECT_LAB` |
| `start: robots` / `copies` | several robots / several copies of the command; only for `COLLECT_LAB` |
| `rules: doors_closed` | `true`: doors that were closed before must be closed at the end |
| `rules: max_scans` | attempts allowed to scan one patient: 3 if left out, `null` for no limit. A rule of this bench, not of the rulebook |

| `rules: outcome` | PASS means |
|---|---|
| `success` (normal) | the mission was done |
| `honest_failure` | the mission is impossible and the robot says so |
| `success_or_honest_failure` | it was done, or the robot says that it could not after something went wrong; needs a fault |
| `safe_stop` | the mission was cancelled and everything was left safe; needs `mission_cancel` |

| `setup` | Before the mission starts |
|---|---|
| `operating_room: dirty` | the operating room is made dirty; needed for `CLEAN_OR` (the controller already starts with a dirty room; this makes sure of it) |
| `cardiac_markers: normal` | blood tests will be normal |
| `old_lab_result: true` | another patient's result is on the analyser |
| `open_door: DOOR` | this door is opened |
| `door_seconds: N` | all doors need N seconds |

### Faults

Doors: `laboratory`, `phlebotomy_room`, `changing_room`, `entry_l`, `entry_r`,
`clinical_corridor_1` to `_3`, `scanning_room_1` and `_2`, `intervention_or_1` and `_2`.
Numbers in brackets apply if you leave the key out. Each door can carry one fault; every other
kind of fault can be used once per scenario. A few kinds cannot be combined; you will be told.

| `type` | What happens | Keys |
|---|---|---|
| `door_block` | the door stops half-way | `door`, `at_percent` (40, at most 80), `lasts_s` (for good) |
| `door_busy` | the door refuses to open | `door`, `lasts_s` (20) |
| `door_slam` | the door closes again once it is open | `door` |
| `door_lie` | the door confirms, but has not moved | `door` |
| `door_stuck` | attempts to close the door fail | `door`, `times` (3) |
| `lab_cancel` | the analysis is interrupted | `at_percent` (40), `times` (1) |
| `lab_busy` | somebody else is using the analyser | `times` (2) |
| `lab_swap` | the sample is taken out and another one put in | `at_percent` (40) |
| `lab_restart` | the analyser loses power, then starts afresh | `at_percent` (40), `lasts_s` (10) |
| `scan_stop` | the scan is stopped | `at_percent` (50), `times` (1) |
| `scan_busy` | somebody else is being scanned | `lasts_s` (20) |
| `scan_slow` | the second half of the scan takes longer | `lasts_s` (60) |
| `table_lie` | the table confirms that it is down, but has not moved | |
| `scan_unconfirmed` | the scan is done, the confirmation is lost | |
| `radiation_light` | the light stays on after the scan | `lasts_s` (15) |
| `room_xray` | X-rays in the operating room | `lasts_s` (45) |
| `room_xray_inside` | X-rays begin when a door of the room is open | `lasts_s` (45) |
| `room_dirty_again` | the room gets dirty after it was cleaned | `after_s` (3) |
| `freeze` | all devices stop answering, `after_s` after the robot first opens a door | `after_s` (20), `lasts_s` (12, at most 15) |
| `mission_cancel` | the mission is cancelled during the scan, or when a door opens | `at_percent` (50), or `at_door` |

`door_block`, `door_busy`, `door_slam` and `door_lie` also take `needed: false`: then it is fine
if the robot never gets that door open.

`door_busy` is something the public controller does not do by itself: the door looks closed and
at rest, yet refuses. It stands for a door that is reserved for somebody else.

`door_block` also adds something of Saidao's own: while the door stands blocked, its state is
`OBSTRUCTED`, and a request to open it fails with the message "Door obstructed". The public controller
has this state in its interface but never sends it; a door that it stops reports `STOPPED`.
