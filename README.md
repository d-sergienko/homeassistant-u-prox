# U-Prox for Home Assistant

Integration with the **U-Prox Web** access control server: controllers, access points (doors),
controller inputs and outputs, door modes and access events. State changes arrive by push
(SignalR), with polling when push is unavailable.

Tested with U-Prox Web 1.6.7988 and Home Assistant 2026.10.

## Installation

Copy `custom_components/u_prox` to the `custom_components` folder of your Home Assistant
configuration (or add this repository to HACS as a custom repository) and restart Home Assistant.

## Configuration

**Settings → Devices & services → Add integration → U-Prox.** Enter the server address, the port
(40001 by default), whether to use HTTPS, and the username and password of a U-Prox Web user.
The password is not stored: only its hash, which the API requires, is kept.

To control doors, the user needs a role with the `SecurityDoorControl` (or `AdminDoorControl`)
right. Without it the integration is read-only and says so during setup.

Options (**Configure**): the polling interval without push, the full resync interval with push,
and a forced API profile.

## Devices and entities

| Device | Entities |
|---|---|
| Server | Push connection; buttons "All doors: normal / blocked / free pass" (disabled by default) |
| Controller | Status, connection, tamper, mains power failure, battery, signal strength; inputs (disabled by default); free relays as switches (disabled by default) |
| Access point | Mode (`select`: Normal / Blocked / Free pass), "Let in" / "Let out" buttons, lock (from the lock relay), status, access event |

Door modes: **Normal** lets people in by card, **Blocked** keeps the door closed even for a valid
card, **Free pass** keeps the lock open. "Let in" / "Let out" open the lock for one passage without
changing the mode; the direction is recorded in the event. "Let out" is created disabled when the
door has no exit reader.

There is no `lock` entity: the lock model of Home Assistant, HomeKit and voice assistants has no
"blocked" state, and the mode select and the buttons already cover the modes and single passages.
The HomeKit bridge of Home Assistant exposes the mode as three mutually exclusive switches.

A mode command completes when the server pushes the new door state (usually within 2–3 seconds).

New controllers and doors appear without a restart. Those deleted on the server become
unavailable, and their devices can be removed manually.

## Languages

The integration is translated into English and Ukrainian. The server sends event texts in the
language of Home Assistant if it is English or Ukrainian, and in its default language otherwise.

## Events

The logbook shows who passed (also under **Activity** on the door's page): each passage is an
entry "Door — event text: name, card XXXX". The door's event entity shows the same text as the
cause of its change, and the last event in full in its attributes. Controller events (tamper,
power) go to the controller's logbook.

Every server event is fired on the event bus as `u_prox_access`; access point events also go
through the door's `event` entity. Categories: `access_granted`, `access_denied`, `passage`,
`not_passed`, `exit_button`, `opened_by_operator`, `mode_changed`, `other`.

Event data: `category`, `message`, `message_code`, `access_granted`, `door`, `door_token`,
`device_id`, `entity_id`, `direction` (`in` / `out`), `user`, `card` (the last 4 characters of the card code),
`department`, `issued`, `controller`, `controller_token`, `access_point`, `access_point_token`,
`event_token`, `entry_id`.

```yaml
triggers:
  - trigger: event
    event_type: u_prox_access
    event_data:
      category: access_denied
actions:
  - action: notify.notify
    data:
      message: "Access denied: {{ trigger.event.data.door }}, card {{ trigger.event.data.card }}"
```

## Server versions

On connection the integration reads the server version (`VersionGet`) and the list of operations
(`/json/help`) and picks an API profile: `v1_6` for 1.6 and newer, `legacy` for servers without
`VersionGet` (the 2018 API). Features the server lacks create no entities. An untested version
raises a warning in **Repairs**.

## Development

```bash
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt ruff
.venv/bin/python -m pytest tests
.venv/bin/ruff check custom_components tests
```

The tests run against a fake U-Prox server (`tests/fake_server.py`: the JSON API and SignalR)
whose data was recorded from a real server and anonymized.
