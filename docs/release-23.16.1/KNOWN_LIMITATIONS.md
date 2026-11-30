# Known limitations: 23.16.1

Everything in `previous-23.16.0/KNOWN_LIMITATIONS.md` still applies. New in 23.16.1:

* **Verified against the fake TFS of the test suite, not your TFS server.** The fake refuses an add-to-suite request
  with 404 when one id is missing, as TFS does, for both the Test Plans API and the legacy Test API. Your server's
  exact answer was not available here; the message now shows it if a test case is ever refused.
* When TFS refuses a test case for a reason that is not about that test case (for example the suite was deleted),
  each test case is tried on its own once, so the message lists them all with the same reason.
* A reused test case that TFS refuses is replaced by a new test case automatically. The old test case is not
  changed; if it still exists elsewhere it stays as it was.
* The browser extension, voice and Windows wrappers are unchanged from 23.16.0 and were not re-measured.
