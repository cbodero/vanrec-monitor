# Vancouver Recreation Availability Monitor

A Python and GitHub Actions project for authorized monitoring of public Vancouver activity detail pages. You do not need to install Python locally. The default course is activity 652553, with alerts for fewer than 5 openings.

## Important before enabling

ACTIVE Network's Terms of Use, section 2, require prior written consent for automated retrieval. See https://www.activenetwork.com/information/terms-of-use . The City also restricts repeated automated access that could overload its website: https://vancouver.ca/your-government/terms-of-use.aspx . Obtain permission for the intended frequency, courses and access method before enabling live requests. The project intentionally starts with live access disabled. The official registration/waitlist information is at https://vancouver.ca/parks-recreation-culture/facility-and-recreation-registration-faq.aspx .

The target URL returned no readable content during independent inspection. Other public activity pages showed the expected numeric phrase and registration headings. The included offline tests validate the program logic with simulated pages, but live HTML, JavaScript rendering, GitHub execution and actual email delivery must still be verified. The monitor does not log in, solve challenges, use undocumented APIs, or attempt to evade restrictions.

## 1. Create the repository

1. Create or sign into a free GitHub account: https://github.com/ .
2. Go to https://github.com/new . Name the repository `recreation-monitor`. Choose Public and optionally initialize with a README (replace that README with this one). Create the repository. Standard hosted runners are free for public repos. The monitored URLs, configuration, and state are public; never include personal names, registration credentials, or private information. A private repository may exceed its included execution allowance.
3. Extract the downloaded ZIP. On the GitHub repository Code tab, choose Add file > Upload files. Upload `monitor.py`, `courses.json`, `state.json`, `requirements.txt`, `test_monitor.py`, `README.md` and `.gitignore` (optional). Commit to `main` (or your default branch).
4. Choose Add file > Create new file. In the filename field type `.github/workflows/monitor.yml`. Open the downloaded `monitor.yml` from the `.github/workflows` folder in a text editor, paste its entire contents into the GitHub editor, and commit to the default branch.
5. In Settings > Actions > General, ensure Actions are enabled and the official checkout and setup-python actions are permitted. The workflow requests `contents: write` so it can commit `state.json`. If your repository policy prevents state pushes, allow read/write workflow permissions where appropriate. Do not enable unrelated privileges or add a personal access token. A branch rule requiring PRs for every commit may prevent this state-writing design.

## 2. Configure Gmail

1. Prefer a dedicated Gmail account for sending notifications if you do not want to grant SMTP access to your main mailbox. You can still receive notifications in your usual Gmail address.
2. Visit https://myaccount.google.com/security and enable 2-Step Verification.
3. Visit https://myaccount.google.com/apppasswords . Create an app password named `Recreation monitor`. Copy the generated 16-character password; remove display spaces when entering it. Do not use your normal Google password. Google may not offer app passwords for organization-managed accounts, security-key-only configurations, or Advanced Protection. See https://support.google.com/accounts/answer/185833 .
4. In GitHub, repository Settings > Secrets and variables > Actions > Secrets > New repository secret, create:
   - `GMAIL_ADDRESS`: the sender's full Gmail address.
   - `GMAIL_APP_PASSWORD`: the generated app password.
   - `NOTIFY_EMAIL`: optional recipient address, if different from the sender. Otherwise omit it.
5. Never place the app password or email address in the source, config or state files. Do not share the password in chat. Revoke the app password in Google if you stop using this project or suspect exposure.

## 3. Test without contacting the website

1. Go to Actions > Recreation availability monitor > Run workflow. Use the default branch.
2. Choose `self_test`, then Run workflow. Open the run and its logs. All 14 tests should pass; this mode neither contacts the website nor sends email.
3. Run again in `test_email` mode. The email subject starts with `[TEST]`, and it explicitly identifies the sample as simulated. Confirm you receive it (check Spam and the sender's Sent folder). Neither test mode changes state.

## 4. Enable live checks, only after obtaining authorization

1. In repository Settings > Secrets and variables > Actions > Variables, create a repository variable named `LIVE_MONITORING_ALLOWED` with value `true` (lowercase), only once the intended monitoring is authorized. If the approved rate is slower, change the cron before enabling.
2. In Actions, manually run `check_only`. It tries Requests and BeautifulSoup first, then ordinary Playwright Chromium rendering if the initial HTML lacks a reliable count. Inspect the log for the actual course name, count and method; compare it against the manually viewed public page. This mode does not send email or change availability history. It may record a safety pause if an access restriction is detected.
3. If the test succeeds, run `monitor` once. A first valid result below the threshold generates one alert, otherwise it simply establishes the baseline. The provided 7-opening initial reference is user-reported, not a verified measurement.
4. The workflow runs automatically thereafter at UTC minutes 2, 7, 12, ... 57 (every five minutes). No local computer is required. GitHub can delay or skip schedules, and inactive public-repo schedules may be disabled after 60 days. See https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows .
5. For each successful change, the workflow commits `state.json`. If the count is unchanged there is no need for another commit. GitHub serializes runs. If email sending fails, that course's previous observation is retained. SMTP and Git commits are separate operations: a rare crash or state push failure after SMTP accepts an email can result in a duplicate on retry. Exactly-once email delivery cannot be guaranteed by this architecture.
6. To stop, set `LIVE_MONITORING_ALLOWED` to `false` or disable the workflow. Do not keep increasing frequency or adding courses without operator consent. One course at five-minute intervals is 288 scheduled checks per day; four courses are 1,152 checks before fallback or browser resource requests. ACTIVE's terms also describe potential charges for over 1,000 page requests per 24 hours. Follow the actual written permission and traffic limits.

## 5. Edit courses (no Python editing needed)

Go to the repository Code tab, open `courses.json`, click the pencil icon, edit the JSON, and commit changes. Each object represents one course. Copy the existing object, add a comma between objects, and paste the new public detail URL and desired name/threshold. Do not reuse the same activity ID. The ID is extracted automatically from the URL. The `name` is used as a fallback if the page's heading cannot be identified. The real activity heading is preferred when available.

- `threshold`: strict upper bound, e.g. 5 means 0-4 when minimum_openings is 0. A count of 5 is not an alert.
- `minimum_openings`: 0 to include explicitly reported zero, 1 to alert only while seats remain.
- `alert_mode`: `crossing` sends once when entering the configured range, then rearms after a valid observation outside the range. `each_change` sends for each different count inside the range. A first valid low result sends in both modes; changing an alert rule re-evaluates the next observation and may send a new alert.
- `enabled`: `false` to temporarily skip a course; `true` to include it. History is retained.
- `fetch_method`: `auto` (recommended) tries Requests first, then Playwright when necessary, and remembers the last successful method. `requests` or `playwright` fixes the chosen method; only use an authorized access method. If the website changes, test the method again.
- `initial_openings`: optional user-reported initial count; use `null` for new courses without a known reference. This is only for the first alert's wording, not a substitute for a valid live observation.
- `availability_pattern`: optional regular expression with exactly one numeric capture group. Default is `\\b(\\d+)\\s+openings?\\s+remaining\\b` in JSON (the doubled backslashes are required). For another phrase such as `4 spots left`, use `"availability_pattern": "\\b(\\d+)\\s+spots?\\s+left\\b"`. The parser still requires a Vancouver activity detail URL and recognizable activity/registration section headings. Other websites need a separate parser.

Missing text, an ambiguous count, a generic `Full` label, a network failure or a server error are not treated as zero. This is deliberate. Only a directly reported numeric count is used for the threshold. The monitor never registers for an activity.

## 6. Troubleshooting

| Symptom | What to do |
|---|---|
| Scheduled job skipped | Live variable is absent or not `true`, workflow disabled, or not on the default branch. |
| No readable numeric availability | Check the URL manually. Review the log and compare the rendered activity page. Do not infer zero. The portal structure may need a parser update. |
| HTTP 401/403/429, challenge or unexpected redirect | All live checks pause and a `paused` record is saved in `state.json`. Disable the live variable and consult the operator. Do not bypass the restriction. Only once authorized and the cause is resolved, remove the top-level `paused` member from state.json (preserve `courses` and valid JSON), then re-enable and test. |
| Timeout or 5xx | No alert; prior count is retained and the next scheduled check may try again. |
| Gmail authentication failure | Verify the sender and app password secrets. Google revokes app passwords when the main password changes. Generate a new one if needed. |
| Test email absent | Check Spam, Sent, recipient and Actions logs. |
| Git push permission denied | Check workflow permissions and branch restrictions. A delivered email may repeat if state persistence failed. Restore write access before resuming. |
| Multiple workflow runs overlap | Concurrency prevents simultaneous state changes. GitHub may skip queued schedules if runs are delayed. |
| GitHub failure emails | These are platform notifications, not availability emails. Adjust your GitHub account's Actions notification preferences if desired, but review run health regularly. |
| Schedule stops after long inactivity | Re-enable it from the Actions tab and manually test. |

## Files

- `monitor.py`: complete Python program.
- `.github/workflows/monitor.yml`: complete cloud workflow.
- `courses.json`: editable monitored-course configuration.
- `state.json`: persistent observation history. Do not edit routinely.
- `requirements.txt`: tested package versions.
- `test_monitor.py`: offline tests.
- `.gitignore`: excludes local bytecode and `.env` files.

The project uses normal Gmail SMTP over TLS (port 465). No credentials are included. The public GitHub runner and ordinary Gmail account are intended to have zero subscription cost, but the monitoring service must be authorized and is not a guaranteed real-time notification service.
