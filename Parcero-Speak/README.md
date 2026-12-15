# Parcero Speak

Short spoken conversations with Mateo. Start in a café in Medellín. Your two goals are to order a coffee with milk and ask the price. A short answer is fine.

## Start on your Mac

1. Stop the old server with Control+C in its Terminal window.
2. Unzip the download in Downloads. Leave the existing parcero-v0.2 folder in place. The two folders should sit side by side.
3. In Terminal run both lines below.

```bash
cd ~/Downloads/Parcero-Speak
../parcero-v0.2/.venv/bin/python bot.py
```

4. Wait for the server to start. Open [Parcero in Chrome](http://127.0.0.1:7860/) in a fresh tab. Use the root address even if you bookmarked the old client.
5. Leave **Gentle** and **Guide me** selected. Read the two English goals, click **Connect**, allow the microphone and listen for Mateo. Close the Terminal window only after you have finished using the server. You can minimise it.

The previous command with `--transport webrtc --host 127.0.0.1` also works. No new API keys or package installs are needed if the original environment is intact. The app reads the existing parcero-v0.2/.env, applies easy.env here, then applies a local .env if present. The defaults select Andrés Orozco, a natural speed of 1.0, a three-second allowance for pauses and a gentle wind-down after ten minutes. There is no hard ten-minute cutoff. End the call whenever you like.

## A first test in about two minutes

- Open **Preview three words** if you like. Press **Connect**. The preview disappears. No live captions or transcript should appear.
- After the greeting, press **Repeat**. Listen for the same words again. Press **Give me an idea** to see a suggestion in English. Answer aloud.
- When it's your turn, press **Give me time**. Say part of an answer, pause for five seconds, then finish. Mateo should wait. Press **I’m ready** when you want him to respond.
- Make at least four spoken replies to trigger the automatic review. Press **End call**. Let the coach finish. Choose **Practise aloud**, replay the question and give a fresh reply before opening the feedback. Opening feedback stops playback. Playing a clip again hides all transcripts.

The coach reviews four or more non-empty recognised turns by default. A short mic test still saves a recording. A call or review uses the paid services configured in your original installation. The menu and practice playback run locally.

## Keep speaking when you get stuck

| Control | What happens |
| --- | --- |
| Repeat | Mateo speaks his last completed line again. It uses speech synthesis, so the delivery can vary. |
| Simplify | Mateo is asked to express the same meaning more simply in Spanish. |
| Give me an idea | A short English idea appears for one of your goals. Press again to cycle through the goals. The suggestions are written for the scene and may not match every turn. |
| Give me a word | Mateo is asked for one useful Spanish word, spoken aloud. |
| Give an example | Mateo is asked for one possible reply, spoken aloud. Try it with one detail changed. |
| Give me time | Tap once to keep your turn across pauses. The mic stays live. Tap again when finished. This works before an answer or while you are speaking, until the system starts sending a reply. |
| Change scene | Move on to the next situation. The goals change too. Only the original scene is scored for goals. |

Spoken help is available between turns. If you prefer an automatic suggestion, select **Suggest an idea after 12 seconds of silence** before connecting. This offers one silent cue after Mateo finishes. Speaking, requesting a cue or holding the turn cancels the timer. With the option off, wait as long as you need before starting to speak. An inactive connection times out after five minutes.

## Prepare in advance and progress

Open the page whenever you want to see your next topic. The microphone starts only when you connect. There are six settings, including a hotel, a supermarket and a flat viewing. You can preview three useful words before a call. The dialogue stays unrehearsed.

**Spanish level** changes the language Mateo uses. **How should Mateo help?** changes who takes the initiative. Keep guidance as long as it helps. Try **Offer choices** on a difficult day, **Guide me** for a narrow prompt, **Let me lead** to ask your own questions, **Add a problem** for a single complication or **Chat with support** for social conversation. These are instructions for Mateo and the exact exchange can vary.

The coach checks practical goals separately from the first attempt at a language target. English ideas, listening support and thinking time are recorded separately. A word or example flags the next reply as supported. A quote is checked against the transcript, but the recogniser and coach can still make mistakes. Check doubtful feedback by ear.

When all goals are achieved and at least one target was independent, the next suggestion changes one detail. Succeed with the variation and the next suggestion moves to another scene. Otherwise the same setup is suggested. Spanish level and support stay under your control. You can override any suggestion before connecting. Speed and length are not scores.

## Recordings, privacy and troubleshooting

The server runs on your Mac. ElevenLabs processes audio for recognition and text for speech. Anthropic receives conversation text and the coaching context. Existing keys stay on the server. The new folder starts a fresh history. It leaves the old installations and their recordings alone.

Session recordings, transcripts, settings, help events and reviews are under `data/sessions` in this folder. Keep that folder and your .env private. You can reopen practice.html from Finder with session.wav beside it. The menu uses the last reviewed session's next.json. Stop the server with Control+C when you finish.

- If you hear nothing, check Chrome's audio output, tab mute and microphone permission. Use **Play Mateo’s audio** if Chrome blocks playback. Check Terminal for a provider or voice-access error. Audio-only calls can produce harmless warnings about missing video tracks.
- If a review fails, inspect the session's coach.log. To retry the latest completed session from this folder, run `../parcero-v0.2/.venv/bin/python coach.py`. Then refresh the page. Set `AUTO_COACH=0` in your local .env to manage reviews manually.
- If the original environment is unavailable, use Python 3.11–3.14 to run `python3 -m venv .venv`, then `.venv/bin/python -m pip install -r requirements.txt`. Copy .env.example to .env, enter the two keys locally and run `.venv/bin/python bot.py`.
- For offline tests use `../parcero-v0.2/.venv/bin/python -m pytest -q` if pytest and pytest-asyncio are installed. Tests use simulated services and synthetic Spanish audio. They do not contact providers.
