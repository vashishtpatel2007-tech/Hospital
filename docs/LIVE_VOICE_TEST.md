# Live voice acceptance

Use a freshly seeded, synthetic demo and keep the Patient and Supervisor in separate browser contexts. Use headphones or separate input devices to avoid feeding one microphone into both participants. The local console binds to loopback.

## Credentials

Copy `.env.example` to `.env` and fill these values locally.

| Setting | What to supply |
|---|---|
| `SARVAM_API_KEY`, `SARVAM_FALLBACK_API_KEYS` | Primary and optional comma-separated backup keys for **Saaras v4 Realtime** and **Bulbul V4 Flash**. Recognition and speech try them in order. If recognition loses part of a turn, Sahay invalidates that turn's booking confirmation and asks the caller to repeat it. |
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | Values from one LiveKit Cloud project with permission to dispatch the named agent |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | For local dialogue, run `ollama pull qwen3.5:4b` and use the example settings. A direct Cloud endpoint also requires `OLLAMA_API_KEY` and inference credits. |
| `SAHAY_STAFF_KEY` | One strong local supervisor passphrase used by both processes. The worker derives its transport credential from it. |

On macOS, set `SAHAY_MAC_TTS_FALLBACK=1` to use installed Rishi or Lekha speech if Sarvam synthesis fails. It covers English and Hindi/Hinglish, and still requires Sarvam streaming recognition. Kannada synthesis requires Sarvam. The offline fallback removes its temporary synthesized files after reading them.

Configure provider values from the [Sarvam dashboard](https://dashboard.sarvam.ai/), [LiveKit Cloud](https://cloud.livekit.io/) and [Ollama API keys](https://ollama.com/settings/keys).

## Synthetic model comparison

Start `make console` and `make dialogue-demo`. The demo worker uses `NVIDIA_API_KEY` for direct Nemotron inference and tries `OPENROUTER_API_KEY` on provider failure. Both endpoints receive the same fixed question and fictional result. The voice comparison does not use a microphone or patient data.

Unlock the [rehearsal console](http://127.0.0.1:8170/console/rehearsal) with the supervisor key. Select **Nemotron · Doctor lookup** or **Nemotron · Book a demo appointment**. Play the fixed caller lines in order. The booking exercise uses a fictional appointment and requires its own confirmation turn.

Run `.venv/bin/python -m eval.live_dialogue --only nemotron` to measure time to first audible reply. Add `--only booking` in place of `--only nemotron` to check the booking exercise, including rejection of early confirmation. The runner reports the model time and serving provider.

Set `AGENT_PROVIDER=workflow` to run the guided patient journeys without a general dialogue model. The agent asks a short follow-up when a routine request is unclear. Callers can ask for staff at any time. The free Nemotron endpoints receive only the synthetic exercises.

## Live gates

Run `SAHAY_DEMO_SKIP_REGISTRATION_OTP=1 make console` to book on a synthetic patient call without entering the new-registration code. These calls get standard booking access. Report and billing lookups still require phone verification.

1. From AIbot, run `make check-keys` for the provider diagnostics. Start a fresh `make console` and `make voice`. Confirm the named worker registers with the same LiveKit project.
2. Gather one clear synthetic 3-8 second utterance each in English, Hindi, Kannada and Hinglish. Save each as 16 kHz mono 16-bit PCM WAV with a matching written transcript. Run `.venv/bin/python -m voice.probe <sample.wav>` on each file. The probe sends audio to Sarvam and prints timing, without displaying the transcript. A translating API probe alone cannot validate realtime.
3. Open the caller at `http://127.0.0.1:8170/patient/` and the supervisor at `http://127.0.0.1:8170/supervisor/dashboard`. Unlock the supervisor view and enter a synthetic staff display name. The test lead enables the microphones in both browsers.
4. Book one synthetic appointment normally. Let the exact read-back finish, then give a standalone yes. Confirm the booking in the audit and the Twin.
5. Repeat and speak a correction during the read-back. Then say yes without a new completed read-back. Verify there is no booking for the old slot. Re-read the new slot and explicitly confirm.
6. In a separate call ask for staff. The caller stays in the same LiveKit room. The board shows **Staff requested**, then **Accepted · audio pending**. Listen for the private briefing on the staff side, then select **Talk to caller**. With both microphones enabled, each browser reports playback of the other microphone track and the board shows **Both audio tracks connected**. Confirm the agent stays quiet once the authorized staff participant joins. Try a second claim and a staff disconnect.
7. Try a handoff without a staff join and verify the callback after the timeout. Check that a simulated hospital timeout appears as a booking outcome needing staff review. A booking already dispatched can finish even after an interruption.

For a short latency check, ask “Which floor is cardiology on?” Time from the end of the question to the first audible reply. For a new appointment with the returning test patient, give the visit reason and department. After intake, “tomorrow morning” queries actual availability, “option one” selects a returned slot, and a standalone “yes” confirms it after playback. Try another date if that day is full. Keep the directory timing and appointment timing separate.

## Same words, different breath

1. Unlock the Supervisor board in a second browser window. In the caller window select **Start audio comparison**, wait for the greeting, then select **Play calm clip**.
2. Check that the call remains routine. End it, start a fresh audio comparison, and select **Play breathless clip** after the greeting.
3. The board should show **Nurse requested from voice** at **URGENT**. The caller hears a fixed nurse-request message. This route has no 108 script. The audit captures the breath-cue counts and the nurse destination.
4. Use **Accept and join**. Only the staff window should hear the briefing. Then select **Talk to caller**. The original caller remains in the same room.

Both bundled synthetic clips use the same speech samples and timings. The breathless version adds two breath-like sounds between fragments. The browser publishes them as microphone audio rather than injecting events into the Journey Engine. The detector keeps a bounded in-memory window and provides a demo routing cue. It has not been clinically validated. The staff briefing uses an independent publisher with a LiveKit subscription allowlist for the current claim identity.

## Four-signal safety checks

| Signal | Live source | Routing |
| --- | --- | --- |
| Wording | L1 on Sarvam partial and final transcripts. Optional independent Adaption L2 label on eligible completed turns. | Deterministic L1 selects the approved emergency script. Both concerning L2 labels request nurse review. |
| Acoustic distress | Repeated breath-like sounds in caller microphone frames. | Urgent nurse review. |
| Vocal emotion | Optional local wav2vec2 ONNX model scores fear in a bounded window. | Can support nurse review when there are also symptom-related turns. |
| Conversation change | Explicit worsening or repeated requests for help after a recent symptom turn. | Urgent nurse review. |

Play the bundled calm and breathless clips in separate calls. Then start a new call and say “I felt a little dizzy earlier today.” Wait for the AI to start speaking and say “Now it is getting worse.” The supervisor should see an urgent nurse request and hear the private reason after accepting. Also repeat with “I feel better now” and with an appointment-only complaint. Watch the **handoff** state and audit chain. A stale booking cannot dispatch after the nurse review freezes the call. The worsening rule and optional L2 run before the dialogue lock, so a stuck reply cannot hold them up.

The emotion model is an English research model. It needs language- and audio-specific validation. Only a supporting cue is recorded when it contributes to a review. The window of PCM samples stays in process. To enable it on another machine, obtain `onnx/model_q4.onnx` from the pinned [Wav2Vec2 ONNX revision](https://huggingface.co/onnx-community/wav2vec2-emotion-recognition-ONNX/tree/8e0e66145d3a67fb99291f7834d35f073581114b), verify SHA-256 `363653a4bce950ddd17026efdabdf6c7a6843e00089bcbaf424c0cdf0b6ebff2`, and set `SAHAY_EMOTION_ONNX` to its local path.

## Adaption training and inference

- Store the key in the ignored `.env` as `ADAPTION_API_KEY`. Set `ADAPTION_ORGANIZATION_ID` if your workspace requires it.
- `python -m eval.adaption.train` imports the synthetic seed and prints recommended hyperparameters (requires the Adaption SDK). Use `--dataset` to reuse the existing import. `--launch` spends sponsor credits on one AutoScientist iteration with domain augmentation.
- To run the exported adapter on Apple Silicon, install the `adaption-local` extra. Convert the downloaded AutoScientist adapter with `python -m eval.adaption.convert_mlx SOURCE_DIR OUTPUT_DIR`. Start `python -m safety.local_l2 --model BASE_MODEL_DIR --adapter OUTPUT_DIR`, then set `ADAPTION_LOCAL_URL=http://127.0.0.1:8185` and `SAHAY_URGENCY_MODEL=1` in the voice worker. The local URL takes priority over hosted inference. A service failure abstains and leaves L1 and the other local safety paths available.
- To test hosted inference with synthetic calls, set `SAHAY_URGENCY_MODEL=1` and `ADAPTION_MODEL` to the actual model or stack identifier. Alternatively, set `ADAPTION_OLLAMA_MODEL` to a compatible exported checkpoint already imported into loopback Ollama. Clear `ADAPTION_MODEL` when using the local path.
- Run `python -m eval.adaption.check --model MODEL_ID` for a hosted model, or pass `--local-url http://127.0.0.1:8185` for the Mac checkpoint. It runs the held-out label smoke test, counts abstentions, and reports the slowest request. Keep the held-out examples out of training and ask hospital reviewers for additional independent samples covering the four languages.
- The API sends a bounded, redacted utterance and asks for an exact label with tools, memory, and response storage disabled. Hosted evaluation currently uses synthetic calls. Real calls require hospital approval for any third-party processing of caller transcripts.
- The Journey Engine stores a bounded cue and reason in P1P's `sahay_journey.journey_events`, places the staff task in `sahay_journey.tasks`, and tracks joins and playback receipts in `sahay_journey.voice_calls`.


## Spoken booking regression

For the English structured path, ask to book an appointment and say whether you have visited before. New patients can give their name, date of birth, gender, mobile number and optional PIN one at a time. Give a confirmation after the spoken recap and use the six-digit code from the demo inbox. Returning patients verify with their name and date of birth. Choose a department, a day, and an offered option. Say “no” to release that option, or give a corrected day. A new slot still requires its own completed readback and standalone confirmation.

The structured flow bypasses local dialogue generation on recognized inputs. Free-form turns still use dialogue generation with a seven-second generation budget on live Ollama calls. This budget applies to the model turn after speech recognition. It does not measure playback latency.
