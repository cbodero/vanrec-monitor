"""Offline tests. No website, GitHub, or Gmail connections are made."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import monitor as m


def course(id='652553', **overrides):
    c = dict(id=id, name='Test activity', url=f'https://{m.HOST}/vancouver/activity/search/detail/{id}',
             enabled=True, threshold=5, minimum_openings=0, alert_mode='crossing',
             fetch_method='auto', availability_pattern=m.DEFAULT_PATTERN, initial_openings=7)
    c.update(overrides)
    return c


def record(c, n, method='requests'):
    return dict(openings=n, name='Test activity', method=method, rule=m.rule(c))


def page(count):
    return f'Description Activity meeting dates Registration dates {count} Notes'


class Tests(unittest.TestCase):
    def test_threshold_crossing_and_rearm(self):
        c = course()
        previous = record(c, 7)
        actual = []
        for count in [6, 5, 4, 3, 3, 0, 6, 2]:
            actual.append(m.should_alert(c, previous, count))
            previous = record(c, count)
        self.assertEqual(actual, [False, False, True, False, False, False, False, True])

    def test_initial_low_and_zero(self):
        c = course()
        self.assertTrue(m.should_alert(c, None, 4))
        self.assertFalse(m.should_alert(c, None, 5))
        self.assertTrue(m.should_alert(c, None, 0))
        self.assertFalse(m.should_alert(course(minimum_openings=1), None, 0))

    def test_each_change(self):
        c = course(alert_mode='each_change')
        self.assertTrue(m.should_alert(c, record(c, 4), 3))
        self.assertFalse(m.should_alert(c, record(c, 3), 3))
        self.assertFalse(m.should_alert(c, record(c, 3), 5))

    def test_changed_rule(self):
        old = course(threshold=3)
        self.assertTrue(m.should_alert(course(threshold=5), record(old, 4), 4))

    def test_numbers_and_spacing(self):
        c = course()
        for value, expected in [('7 openings remaining', 7), ('1 opening remaining', 1),
                                ('0 openings remaining', 0), ('4\n openings\xa0remaining', 4)]:
            self.assertEqual(m.parse_activity(page(value), 'Test activity', c), (expected, 'Test activity'))

    def test_missing_full_and_ambiguous(self):
        c = course()
        for text in [page(''), page('Full'), page('3 openings remaining 4 openings remaining'),
                     '7 openings remaining', page('unknown') + ' 3 openings remaining']:
            self.assertIsNone(m.parse_activity(text, '', c))

    def test_block_and_redirect(self):
        c = course()
        with self.assertRaises(m.AccessBlocked):
            m.parse_activity('Please verify you are human', '', c)
        with self.assertRaises(m.AccessBlocked):
            m.verify_destination('https://example.com/', c)
        for status in (401, 403, 429):
            with self.assertRaises(m.AccessBlocked):
                m.verify_http(status)
        with self.assertRaises(m.CheckError):
            m.verify_http(503)

    @patch('monitor.requests.get')
    def test_html_extraction(self, get):
        c = course()
        get.return_value = Mock(status_code=200, url=c['url'], text='''<html><body>
          <h1>Test activity</h1><h2>Description</h2><h4>Registration dates</h4>
          <script>99 openings remaining</script><div hidden>8 openings remaining</div>
          <div style="display:none"><span style="color:red">6 openings remaining</span></div>
          <span>4</span><span>openings remaining</span><h5>Notes</h5></body></html>''')
        self.assertEqual(m.request_check(c), (4, 'Test activity'))

    @patch('monitor.browser_check')
    @patch('monitor.request_check', return_value=None)
    def test_browser_fallback(self, request, browser):
        c = course()
        browser.return_value = (4, 'Test activity')
        self.assertEqual(m.observe(c, None), (4, 'Test activity', 'playwright'))
        request.assert_called_once()
        request.reset_mock()
        self.assertEqual(m.observe(c, record(c, 4, 'playwright')), (4, 'Test activity', 'playwright'))
        request.assert_not_called()

    @patch('monitor.browser_check')
    @patch('monitor.requests.get', side_effect=requests.Timeout)
    def test_timeout_does_not_trigger_fallback(self, get, browser):
        with self.assertRaises(m.CheckError):
            m.observe(course(), None)
        browser.assert_not_called()

    @patch('monitor.observe')
    def test_authorization_guard(self, observe):
        with patch.dict(os.environ, {'LIVE_MONITORING_ALLOWED': 'false'}):
            self.assertEqual(m.run('monitor'), 2)
        observe.assert_not_called()

    def test_independent_course_state_and_duplicate_suppression(self):
        a, b = course(), course('123456', threshold=3)
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / 'state.json'
            state.write_text(json.dumps({'version': 1, 'courses': {}}))
            with patch.object(m, 'STATE', state), patch.dict(os.environ, {'LIVE_MONITORING_ALLOWED': 'true', 'GITHUB_ACTIONS': 'false'}), \
                    patch.object(m, 'load_courses', return_value=[a,b]), patch.object(m.time, 'sleep'), \
                    patch.object(m, 'observe', side_effect=[(4,'A','requests'), (3,'B','requests'), (3,'A','requests'), (2,'B','requests')]), \
                    patch.object(m, 'send_alert') as send:
                self.assertEqual(m.run('monitor'), 0)
                self.assertEqual(m.run('monitor'), 0)
                self.assertEqual([call.args[0]['id'] for call in send.call_args_list], ['652553','123456'])
                self.assertEqual(m.load_state()['courses']['652553']['openings'], 3)
                self.assertEqual(m.load_state()['courses']['123456']['openings'], 2)

    def test_no_alert_on_error_or_unsent_email_and_pause(self):
        c = course()
        initial = {'version': 1, 'courses': {c['id']: record(c, 7)}}
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / 'state.json'
            state.write_text(json.dumps(initial))
            with patch.object(m, 'STATE', state), patch.dict(os.environ, {'LIVE_MONITORING_ALLOWED': 'true', 'GITHUB_ACTIONS': 'false'}), \
                    patch.object(m, 'load_courses', return_value=[c]), patch.object(m.time, 'sleep'), \
                    patch.object(m, 'observe', side_effect=[m.CheckError('timeout'), (4,'A','requests'), m.AccessBlocked('HTTP 429')]) as obs, \
                    patch.object(m, 'send_alert', side_effect=OSError('SMTP failed')) as send:
                self.assertEqual(m.run('monitor'), 1)
                send.assert_not_called()
                self.assertEqual(m.load_state(), initial)
                self.assertEqual(m.run('monitor'), 1)
                self.assertEqual(m.load_state(), initial)
                self.assertEqual(m.run('monitor'), 2)
                self.assertIn('paused', m.load_state())
                self.assertEqual(m.load_state()['courses'], initial['courses'])
                self.assertEqual(m.run('monitor'), 2)
                self.assertEqual(obs.call_count, 3)

    @patch('monitor.send_email')
    @patch('monitor.observe')
    def test_test_email_no_network_fetch(self, obs, email):
        with patch.dict(os.environ, {'LIVE_MONITORING_ALLOWED': 'false'}):
            self.assertEqual(m.run('test_email'), 0)
        obs.assert_not_called()
        self.assertIn('[TEST]', email.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
