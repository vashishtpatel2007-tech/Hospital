# Sahay · Cassette Labs PS-01

[Official Code Red Track 2 brief](https://www.codered26.xyz/tracks/track-2/problems/ps-1)

Sahay serves front-desk teams that handle appointment calls, preparation questions and handoffs. Patients get one receptionist for routine operations. Supervisors get a queue and a record of what the assistant did. The demo uses generated Sunrise Hospital records and a loopback server.

## Architecture

```mermaid
flowchart LR
    Patient["Patient browser"] --> RTC["LiveKit audio room"]
    RTC --> ASR["Sarvam Saaras + Silero"]
    ASR --> Brain["Sahay turn handler"]
    Brain --> Rules["Urgency rules and reply guard"]
    Brain --> Docs["Approved synthetic policy catalog"]
    Brain --> Model["Claude Haiku 5.5"]
    Brain --> Journey["Journey Engine · FastAPI"]
    Journey --> Twin["Hospital Twin · HTTP"]
    Twin --> DB1["Synthetic hospital SQLite"]
    Journey --> DB2["Journey, tasks and chained audit"]
    DB2 --> Board["Supervisor console"]
    Board --> RTC
    DB2 --> Outbox["Simulated messages"]
    Brain --> TTS["Sarvam Bulbul"]
    TTS --> RTC
```

The rehearsal path uses a guided browser conversation and the same guarded Journey tools. The console is served by FastAPI with plain browser JavaScript. It uses one server command and needs no separate Node server. The speech worker is optional and runs as a separate LiveKit process.

### AI boundary

Claude handles free-form conversation and proposes structured tool calls. The Journey Engine checks verification, current state, patient ownership and confirmation. Explicit emergency phrases, approved policy responses, and the configured refusal rules run independently of the LLM. An opt-in second-level classifier can raise a staff escalation. The classifier is called before the normal response and has a short timeout. Language-model and speech-provider behavior must be measured using synthetic calls before judging. Staff decide clinical actions and handle escalations.

## Demo checklist

1. Choose **New patient**. Register with the simulated OTP, review the offered slot and confirm. Inspect the booking audit and simulated confirmation.
2. Choose **Returning patient**. Verify the synthetic identity, move the same appointment and ask what to bring. The console shows the source ID for the approved checklist.
3. Choose **Urgent symptoms**. The deterministic rule creates escalation and transfer tasks. Open the audit and resolve the escalation as the supervisor. For a live audio demo, join the caller's room as staff from a separate window.
4. Take a booked visit through preparation, check-in, consultation and follow-up. The demo clock moves the Twin into the appointment date. Check-in updates the Twin. The outbox reconciles on a short interval and uses a persistent uniqueness constraint for reminders for each appointment start time.
5. Simulate a hospital outage. Show the error and queued staff work, restore the Twin, and retry.

## Evaluation

| Gate | How to run |
|---|---|
| Deterministic product acceptance | `.venv/bin/python -m pytest tests/test_console.py` |
| Existing unit and real local HTTP pipeline tests | `make test` |
| Validate the 60 scenario definitions | `make scenarios-check` |
| No-key scenario runs | `make scenarios-offline`. Runs 28 deterministic scenarios, three times each. |
| Real Claude evaluation | `make scenarios`. Runs all 60 scenarios, three times each. |
| Voice end-to-end | Use separate caller and supervisor browser windows with `make console` and `make voice`. Verify both directions of audio, speech interruption, real staff takeover and latency. |

The acceptance suite includes multilingual emergency and routine inputs, approved knowledge retrieval and knowledge gaps, the three required demo workflows, supervisor access, simulated notifications and service recovery. The 60-case scenario suite combines scripted role-play, single-turn routing checks and multi-turn simulated callers. Report the credential-free subset and the live-model results independently. The voice audit can capture first response text timing from the completed turn. End-of-speech to audible response and interruption latency require a recorded voice run.

## Remaining gates

Live room dispatch, recognition, synthesis, human audio takeover and Claude output require the configured accounts and a microphone test. Patient messages are simulated. The repository contains a provider-check script for WhatsApp and Plivo, while real inbound channel webhooks, messages and PSTN are later work. Supplied policies are approved for the synthetic demo. Clinical preparation material needs hospital approval before use. The packaged Postgres/pgvector setup still needs a successful local Docker or staging run. Before a real deployment, use authenticated staff identities, persistent callback routing, approved policy and retention controls, and the target hospital's integration.
