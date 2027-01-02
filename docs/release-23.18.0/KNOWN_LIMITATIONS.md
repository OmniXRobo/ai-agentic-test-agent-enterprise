# Known limitations: 23.18.0

Everything in `previous-23.16.1/KNOWN_LIMITATIONS.md` and `previous-23.16.0/KNOWN_LIMITATIONS.md` still applies. New in
23.18.0:

* **Verified against the fake TFS and the test sites of the test suite, not your TFS server or applications.** Check
  your own process (work item types, custom fields, ready states) on a test project first; `orchestrator.ready_states`
  sets the ready states explicitly if the automatic rule does not match your process.
* The orchestrator's plan is built by rules that know the usual QA wording (English and Arabic). An instruction with
  none of those words goes to the local AI; without the local AI it is handled as a single command.
* The guided playback step of a plan plays recorded flows; the first recording is made by a person.
* Requirement analysis and its test cases are made by rules from the work item's text; a criterion with nothing
  testable is reported as a gap, not given an invented test.
* TFS relations a server does not support are not forced; the evidence is attached to the test case instead.
* Setup.exe is still not code-signed (SmartScreen shows "Unknown publisher"); see INSTALLATION_GUIDE.md.
* The Windows wrappers and the Setup wizard on Windows run in the repository's Windows CI, not in this build.
