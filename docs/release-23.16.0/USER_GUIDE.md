# User guide: SkyGuard QA 23.16.0

Everything in `previous-23.15.1/USER_GUIDE.md` still applies. Press Ctrl+F5 once after the upgrade.

## Voice commands

1. Say the page you want: "open scheduled runs", "open notifications", "افتح الإشعارات", "كابتن افتح سير عمل الوكلاء",
   or mixed: "open الإشعارات". Every page of the left menu can be named, in English or Arabic.
2. If the reply asks "Did you mean ...?", press the page you meant (or say it again).
3. Requests that are not navigation ("generate test cases for user story 118") work as before and use the local AI.
4. **Voice > Advanced: speed**:
   * *End of speech* (default 0.7 s): how long a pause ends a command. Lower for short commands, higher if you are cut
     off mid-sentence.
   * *Fast commands* (on): navigation matched on the PC. Turn off only to compare with the old behaviour.
   * *Beam size* (5), *CPU threads* (0 = automatic), *Device* (`cpu`, or `auto` to use a CUDA GPU when present).
5. **Voice > Advanced diagnostics: voice performance** shows where the time of the last commands went: speech,
   end of speech, recognition, matching, AI calls, and the CPU and memory of the application and the speech server.

## Recording and playback (Guided Browser Automation)

Nothing changes in how you record. What changes:

* A click on an icon is recorded on its button, with the button's name.
* Each step keeps several ways to find its element (role and name, label, row of a table, section, text ...), saved
  with the script.
* If a page now shows several elements like the recorded one (three "Select" buttons), playback uses the one in the
  recorded row or section. If it cannot tell them apart, the step stops with a clear message and **nothing is
  clicked**; the message lists the candidates (and Self-healing offers them for you to confirm when it found some).
* Scripts recorded before 23.16.0 play back as before. Record a step again to give it the new fingerprint.
* **Download as pytest** files use the same rule and open the browser chosen in Preferences.
