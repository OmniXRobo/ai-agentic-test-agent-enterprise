# User guide: SkyGuard QA 23.16.1

Everything in `previous-23.16.0/USER_GUIDE.md` still applies. Press Ctrl+F5 once after the upgrade.

## Creating generated test cases in a suite

1. **Test Cases**: choose the test plan, sprint, suites and user stories and press **Generate test cases** (as before).
2. Review the cases. A case that looks like a test case already linked to the story shows **On publish: Reuse
   existing #id** (the closest one is proposed); choose "Create a new test case" to create it anyway.
3. Keep **Select all** checked (or select the cases you want) and press **Create selected test cases in this suite**.
4. The message says how many were created and reused. Each test case is linked to its user story (Tested By) and
   tagged with its testing type and story.
5. If TFS refused a test case, the message and the result card list it with TFS's reason, and the case shows
   **not in the suite yet**. Fix the cause (for example the suite or a permission), then press Create again: it is
   added to the suite, not created a second time.
6. With **Create in TFS when done**, the page shows the run as running until the cases are in the suite; Create is
   available after that.
