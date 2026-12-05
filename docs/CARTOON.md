# The animated series (cartoon episodes)

A daily character series made almost entirely on this machine: the LLM writes one short episode
(~300 tokens, `Episode` in models.py); everything else is local and free of video credits.

| Step | What happens | Where |
| --- | --- | --- |
| Write | Hook, 8-14 lines (speaker, emotion, story beat, on-screen callout), real fact, comment question, caption | `agents/episode.py`, `prompts/episode.md` |
| Fact-check | Every line and the end-card fact are checked (`cartoon.factcheck`); a failing draft is rewritten once with the checker's notes, and one that still fails is held for a human (`attention`) instead of published | `flows/cartoon.py` |
| Voice | Each line in the character's voice (Kokoro, local), pitch/echo treatment, trimmed and timed | `video/cartoon.py` |
| Lip-sync | Per-frame mouth envelopes for Glim, Dot and the villain | `video/cartoon.py` |
| Scene | `scenes/cartoon` plans shots, eyelines, expressions and events (strain, danger, lights_off, glow, celebrate) from the episode; headless Chromium records it frame by frame | `scenes/` |
| Sound | Original score from the story beats, ducked under the dialogue | `video/cartoon_score.py` |
| Reel | -14 LUFS, 1080x1920, cover frame; the item lands at EDITED and publishes like any other video | `flows/cartoon.py` |

## Use it

```bash
uv pip install -e ".[all,dev]"   # includes kokoro-onnx, soundfile, numpy
vw cartoon setup                 # once: voice model (Hugging Face) + scene libraries (npm, scenes/)
vw cartoon write --topic "why baby anglerfish can't glow"   # review a script (one LLM call)
vw cartoon make                  # write + voice + render + score; lands at 'edited'
```

Daily: `cartoon.enabled: true` and `cartoon.per_day: 1` in the channel YAML; the autopilot makes the day's
episode before its normal run. Episodes count in the growth analytics, experiments and the weekly compilation like any Short. Rendering uses one browser per CPU core minus one (`cartoon.shards: 0`). Needs ffmpeg (with rubberband for voice treatments; `voice_fx: false` otherwise),
Node and Playwright's Chromium. Network: huggingface.co and its download CDN for the one-time model download.
