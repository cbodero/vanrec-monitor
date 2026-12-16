"""Threshold-based monitor for authorized public Vancouver activity pages."""
import argparse
import json
import logging
import os
import re
import smtplib
import ssl
import subprocess
import sys
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / 'courses.json'
STATE = ROOT / 'state.json'
HOST = 'anc.ca.apm.activecommunities.com'
DETAIL = re.compile(r'/vancouver/activity/search/detail/(\d+)/?')
DEFAULT_PATTERN = r'\b(\d+)\s+openings?\s+remaining\b'
BLOCK = re.compile(
    r'verify (?:that )?you are human|access denied|too many requests|'
    r'unusual traffic|checking your browser|complete the captcha|'
    r'just a moment\s*\.{2,}|you have been blocked|security challenge', re.I
)
TZ = ZoneInfo('America/Vancouver')
log = logging.getLogger('monitor')


class CheckError(Exception):
    """No reliable observation; leave availability unchanged."""


class AccessBlocked(CheckError):
    """Stop all live checks until the operator reviews the restriction."""


def now():
    return datetime.now(TZ).isoformat(timespec='seconds')


def normalize(text):
    return ' '.join(text.split())


def activity_id(url):
    parsed = urlsplit(url)
    match = DETAIL.fullmatch(parsed.path)
    if (parsed.scheme != 'https' or parsed.netloc != HOST or not match):
        raise ValueError('Use a public HTTPS Vancouver activity detail URL.')
    return match.group(1)


def load_courses():
    raw = json.loads(CONFIG.read_text(encoding='utf-8'))
    if not isinstance(raw, list) or not raw:
        raise ValueError('courses.json must contain a nonempty JSON array.')
    result, seen = [], set()
    for c in raw:
        c = dict(c)
        c['id'] = activity_id(c['url'])
        if c['id'] in seen:
            raise ValueError(f'Duplicate activity ID: {c["id"]}')
        seen.add(c['id'])
        c.setdefault('name', '')
        c.setdefault('enabled', True)
        c.setdefault('threshold', 5)
        c.setdefault('minimum_openings', 0)
        c.setdefault('alert_mode', 'crossing')
        c.setdefault('fetch_method', 'auto')
        c.setdefault('availability_pattern', DEFAULT_PATTERN)
        c.setdefault('initial_openings', None)
        for k in ('threshold', 'minimum_openings'):
            if type(c[k]) is not int or c[k] < 0:
                raise ValueError(f'{k} must be a nonnegative integer.')
        if c['threshold'] <= c['minimum_openings']:
            raise ValueError('threshold must exceed minimum_openings.')
        if c['alert_mode'] not in ('crossing', 'each_change'):
            raise ValueError('alert_mode must be crossing or each_change.')
        if c['fetch_method'] not in ('auto', 'requests', 'playwright'):
            raise ValueError('Invalid fetch_method.')
        if type(c['enabled']) is not bool or not isinstance(c['name'], str):
            raise ValueError('enabled must be true/false; name must be text.')
        initial = c['initial_openings']
        if initial is not None and (type(initial) is not int or initial < 0):
            raise ValueError('initial_openings must be a nonnegative integer or null.')
        if re.compile(c['availability_pattern'], re.I).groups != 1:
            raise ValueError('availability_pattern must capture exactly one number.')
        if c['enabled']:
            result.append(c)
    return result


def load_state():
    # Never silently replace corrupt or missing state: that could repeat alerts.
    state = json.loads(STATE.read_text(encoding='utf-8'))
    if state.get('version') != 1 or not isinstance(state.get('courses'), dict):
        raise ValueError('Invalid state.json. Restore the last valid version.')
    for key, record in state['courses'].items():
        if (not isinstance(record, dict) or type(record.get('openings')) is not int
                or record['openings'] < 0 or not isinstance(record.get('rule'), dict)):
            raise ValueError(f'Invalid saved record for activity {key}.')
    return state


def git(*args):
    subprocess.run(['git', *args], cwd=ROOT, check=True)


def save_state(state):
    """Commit each changed observation, before checking the next course."""
    temp = STATE.with_suffix('.tmp')
    temp.write_text(json.dumps(state, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    temp.replace(STATE)
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        return
    branch = os.environ['GITHUB_REF_NAME']
    git('config', 'user.name', 'github-actions[bot]')
    git('config', 'user.email', '41898282+github-actions[bot]@users.noreply.github.com')
    git('add', '--', 'state.json')
    if subprocess.run(['git', 'diff', '--cached', '--quiet'], cwd=ROOT).returncode == 0:
        return
    git('commit', '-m', 'Update recreation monitor state')
    try:
        git('push', 'origin', f'HEAD:refs/heads/{branch}')
    except subprocess.CalledProcessError:
        # A config edit may have landed during the run. Never force-push.
        git('pull', '--rebase', 'origin', branch)
        git('push', 'origin', f'HEAD:refs/heads/{branch}')


def verify_destination(url, course):
    try:
        same = activity_id(url) == course['id']
    except ValueError:
        same = False
    if not same:
        raise AccessBlocked('Unexpected redirect; activity URL no longer matches.')


def verify_http(status):
    if status in (401, 403, 429):
        raise AccessBlocked(f'HTTP {status}; access restricted or rate limited.')
    if status != 200:
        raise CheckError(f'HTTP {status}; no observation.')


def parse_activity(text, heading, course):
    """Extract one unambiguous count in the activity registration section."""
    text = normalize(text)
    if BLOCK.search(text):
        raise AccessBlocked('Possible access restriction or human-verification page.')
    if not re.search(r'\b(?:Activity meeting dates|Description|More Information)\b', text, re.I):
        return None
    section = re.split(r'\bRegistration dates\b', text, maxsplit=1, flags=re.I)
    if len(section) != 2:
        return None
    registration = re.split(r'\bNotes\b', section[1], maxsplit=1, flags=re.I)[0]
    matches = re.findall(course['availability_pattern'], registration, flags=re.I)
    if not matches or any(not x.isdecimal() for x in matches):
        return None
    numbers = {int(x) for x in matches}
    if len(numbers) != 1:
        return None
    name = normalize(heading or '')
    if not name or name.lower() in ('vancouver recreation', 'activity detail', 'activities'):
        name = course['name'] or f'Vancouver activity {course["id"]}'
    return numbers.pop(), name


def request_check(course):
    try:
        response = requests.get(course['url'], timeout=(10, 20), headers={
            'User-Agent': 'PersonalRecreationAvailabilityMonitor/1.0',
            'Accept-Language': 'en-CA,en;q=0.9',
        })
    except requests.RequestException as exc:
        raise CheckError(f'Network failure: {type(exc).__name__}') from exc
    verify_http(response.status_code)
    verify_destination(response.url, course)
    soup = BeautifulSoup(response.text, 'html.parser')
    for node in soup.select('script, style, noscript, template, [hidden], [aria-hidden="true"]'):
        if node.attrs is not None:
            node.decompose()
    # Inline-hidden elements are not availability evidence.
    for node in soup.select('[style]'):
        if node.attrs is not None and re.search(r'display\s*:\s*none|visibility\s*:\s*hidden', node.get('style', ''), re.I):
            node.decompose()
    heading = soup.find('h1')
    return parse_activity(soup.get_text(' ', strip=True),
                          heading.get_text(' ', strip=True) if heading else '', course)


def browser_check(course):
    from playwright.sync_api import sync_playwright, Error as PlaywrightError
    try:
        with sync_playwright() as p:
            if not Path(p.chromium.executable_path).is_file():
                subprocess.run([sys.executable, '-m', 'playwright', 'install',
                                '--with-deps', 'chromium'], check=True)
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(locale='en-US')
                response = page.goto(course['url'], wait_until='domcontentloaded', timeout=30000)
                if response is None:
                    raise CheckError('No browser navigation response.')
                verify_http(response.status)
                # Watch for the actual rendered content, not a fixed sleep or API guess.
                end = time.monotonic() + 25
                while time.monotonic() < end:
                    verify_destination(page.url, course)
                    body = page.locator('body').inner_text(timeout=5000)
                    headings = page.locator('h1')
                    heading = headings.first.inner_text(timeout=3000) if headings.count() else ''
                    result = parse_activity(body, heading, course)
                    if result is not None:
                        return result
                    page.wait_for_timeout(1000)
                return None
            finally:
                browser.close()
    except (PlaywrightError, subprocess.CalledProcessError) as exc:
        raise CheckError(f'Browser failure: {type(exc).__name__}') from exc


def observe(course, previous):
    method = course['fetch_method']
    if method == 'auto':
        # Reuse the last working method to avoid repeated double page loads.
        method = (previous or {}).get('method', 'requests')
        if method not in ('requests', 'playwright'):
            method = 'requests'
    if method == 'requests':
        result = request_check(course)
        if result is None and course['fetch_method'] == 'auto':
            log.info('Initial HTML lacks a reliable count; trying normal browser rendering.')
            method = 'playwright'
            result = browser_check(course)
    else:
        result = browser_check(course)
    if result is None:
        raise CheckError('No unique numeric availability in the registration section.')
    return result[0], result[1], method


def rule(course):
    return {k: course[k] for k in ('threshold', 'minimum_openings', 'alert_mode',
                                    'availability_pattern')}


def qualifies(course, count):
    return course['minimum_openings'] <= count < course['threshold']


def should_alert(course, previous, count):
    if not qualifies(course, count):
        return False
    if previous is None or previous['rule'] != rule(course):
        return True
    old = previous['openings']
    if course['alert_mode'] == 'each_change':
        return old != count
    return not qualifies(course, old)


def describe(count):
    return f'{count} opening{"" if count == 1 else "s"} remaining'


def send_email(subject, body):
    sender = os.environ.get('GMAIL_ADDRESS', '').strip()
    recipient = os.environ.get('NOTIFY_EMAIL', '').strip() or sender
    password = os.environ.get('GMAIL_APP_PASSWORD', '').replace(' ', '')
    if not sender or not recipient or not password:
        raise RuntimeError('Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD in GitHub Secrets.')
    message = EmailMessage()
    message['From'] = sender
    message['To'] = recipient
    message['Subject'] = subject
    message.set_content(body)
    with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=30,
                          context=ssl.create_default_context()) as smtp:
        smtp.login(sender, password)
        refused = smtp.send_message(message)
        if refused:
            raise RuntimeError('Gmail refused the recipient.')


def send_alert(course, previous, count, name):
    if previous is not None:
        old = describe(previous['openings'])
    elif course['initial_openings'] is not None:
        old = describe(course['initial_openings']) + ' (initial reference, not independently verified)'
    else:
        old = 'Not previously measured'
    send_email('Vancouver Recreation Registration - Availability Changed!',
               f'Activity: {name}\n'
               f'Activity ID: {course["id"]}\n\n'
               f'Previous availability: {old}\n'
               f'Current availability: {describe(count)}\n'
               f'Alert range: {course["minimum_openings"]} to {course["threshold"] - 1} openings\n'
               f'Checked: {now()} (Vancouver local time)\n\n'
               f'Check the registration page:\n{course["url"]}\n\n'
               'Availability can change before you register.')


def run(mode):
    courses = load_courses()
    if mode == 'test_email':
        send_email('[TEST] Vancouver Recreation availability monitor',
                   'This is a simulated email, not a live observation.\n\n'
                   'Example: 7 openings remaining -> 4 openings remaining.\n'
                   'Your email setup is working. No website was contacted and no state changed.\n'
                   f'Checked: {now()}')
        log.info('Test email accepted by Gmail.')
        return 0
    if os.environ.get('LIVE_MONITORING_ALLOWED', '').lower() != 'true':
        log.error('Live requests are disabled. Obtain written authorization first.')
        return 2
    state = load_state()
    if state.get('paused'):
        log.warning('Monitoring is paused: %s. Review with the operator before resuming.',
                    state['paused']['reason'])
        return 2
    failed = False
    for course in courses:
        key = course['id']
        previous = state['courses'].get(key)
        try:
            count, name, method = observe(course, previous)
        except AccessBlocked as exc:
            log.error('%s: %s Pausing ALL live monitoring.', key, exc)
            state['paused'] = {'reason': str(exc), 'date': now()}
            save_state(state)
            return 2
        except CheckError as exc:
            log.warning('%s: %s Keeping previous state.', key, exc)
            failed = True
            continue
        log.info('%s | %s | %s | %s', key, name, describe(count), method)
        if mode == 'check_only':
            continue
        alert = should_alert(course, previous, count)
        record = {'openings': count, 'name': name, 'method': method, 'rule': rule(course)}
        if alert:
            try:
                send_alert(course, previous, count, name)
            except (OSError, smtplib.SMTPException, RuntimeError) as exc:
                log.error('%s: email failed (%s); leaving state unchanged.', key, type(exc).__name__)
                failed = True
                continue
            log.info('%s: alert accepted by Gmail.', key)
        else:
            log.info('%s: no alert needed.', key)
        if previous != record:
            state['courses'][key] = record
            save_state(state)
        # Avoid simultaneous bursts across courses.
        time.sleep(1)
    return 1 if failed else 0


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['monitor', 'check_only', 'test_email'], default='monitor')
    args = parser.parse_args()
    try:
        sys.exit(run(args.mode))
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        # No credentials or HTTP response bodies are printed.
        log.error('Monitor stopped: %s', type(exc).__name__)
        sys.exit(1)
