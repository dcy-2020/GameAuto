"""No real game, desktop, API or account data. Use a virtual clock throughout."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from gameauto.adapters import GAMES
from gameauto.ai import AIAssistant
from gameauto.config import normalize_config, validate_config
from gameauto.control import Control
from gameauto.models import TaskResult, TimelineEvent, Status
from gameauto.patrol import Patrol, Scene, fingerprint
from gameauto.runner import TaskRunner
from test_maa_evidence import event
from test_maa_monitoring_fix import Clock, FastControl


def waiting(n):
    return (f'2026-11-17 09:{42 + n // 60:02}:{n % 60:02},015 INFO TaskExecutor DailyTask:'
            f'等待登录：Box(name=Labels.switch_account, x={1800 + n}, confidence={n})')


def frame(level=70, hwnd=10):
    return Scene(hwnd, (0, 0, 400, 200), bytes([level] * 300), 'synthetic-preview')


class PatrolTests(unittest.TestCase):
    def setUp(self):
        self.cfg = normalize_config({'enable_ai_assist': True})
        self.patrol = Patrol(self.cfg, 0)
        self.task = TaskResult('ww')
        self.patrol.observe(0, self.task, [])

    def test_defaults_and_disable_switches(self):
        for k in ('ai_repeat_timeout', 'ai_progress_timeout', 'ai_scene_timeout', 'ai_patrol_interval'):
            self.assertFalse(validate_config(dict(self.cfg, **{k: 0}), False))
            for bad in (True, -1, '60'):
                self.assertTrue(validate_config(dict(self.cfg, **{k: bad}), False))
            self.cfg[k] = 0
        self.assertTrue(validate_config(dict(self.cfg, ai_scene_interval=0), False))
        self.assertFalse(self.patrol.wants_sample(0))
        for t in range(0, 300, 5):
            self.patrol.observe(t, self.task, [waiting(t)])
        self.assertIsNone(self.patrol.decide(300, 0, self.task))

    def test_variable_login_records_repeat_across_multiple_polls(self):
        for t in range(0, 61, 10):
            self.patrol.observe(t, self.task, [waiting(t), 'API_KEY=secret-1234'])
            if t < 60:
                self.assertIsNone(self.patrol.decide(t, 0, self.task))
        review = self.patrol.decide(60, 0, self.task)
        self.assertIn('日志重复', review.reason)
        self.assertIn('等待登录', review.context)
        self.assertNotIn('secret', review.context)
        self.assertFalse(review.observe_only)
        self.assertIn(fingerprint(waiting(99)), review.repeats)
        self.assertNotEqual(fingerprint('count=1'), fingerprint('count=2'))
        self.assertIsNone(fingerprint("windows_graphics:destroy windows capture"))
        self.assertNotEqual(fingerprint('run 1/12'), fingerprint('run 2/12'))
        self.assertIsNone(fingerprint('DailyTask:每日任务已完成'))

    def test_one_burst_and_changing_counts_do_not_mean_stall(self):
        self.patrol.observe(0, self.task, [waiting(1)] * 999)
        for t in range(5, 70, 5):
            self.patrol.observe(t, self.task, [f'run {t}/100'])
        self.assertIsNone(self.patrol.decide(65, 0, self.task))

    def test_stable_frames_with_jitter_and_reset_on_window_change(self):
        for t, level in [(0, 70), (20, 71), (40, 72)]:
            self.patrol.sample(t, frame(level))
            self.assertIsNone(self.patrol.decide(t, 0, self.task))
        self.patrol.sample(60, frame(70))
        review = self.patrol.decide(60, 0, self.task)
        self.assertEqual(review.reason, '画面停滞')
        self.assertIsNotNone(review.previous)
        self.patrol.sample(80, frame(hwnd=11))
        self.assertIsNone(self.patrol.decide(80, 0, self.task))
        self.patrol.sample(100, None)
        self.assertFalse(self.patrol.samples)

    def test_moving_image_or_gap_cannot_accumulate_stillness(self):
        for t, color in [(0, 70), (20, 120), (40, 145), (100, 145), (120, 145)]:
            self.patrol.sample(t, frame(color))
            self.assertIsNone(self.patrol.decide(t, 0, self.task))

    def test_stage_change_resets_samples_and_repetition_but_not_periodic_clock(self):
        for t in range(0, 180, 10):
            self.patrol.observe(t, self.task, [waiting(t)])
            self.patrol.sample(t, frame())
        self.task.timeline.append(TimelineEvent('[1234] 领取电台奖励', 180))
        self.patrol.observe(180, self.task, ['领取电台奖励'])
        review = self.patrol.decide(180, 0, self.task)
        self.assertEqual(review.reason, '定期巡检')
        self.assertTrue(review.observe_only)
        self.assertIn('领取电台奖励', review.context)
        self.assertNotIn('1234', review.context)
        self.assertIsNone(review.previous)

    def test_no_stage_progress_is_passive_and_unknown_label_private(self):
        self.cfg['ai_patrol_interval'] = 0
        self.task.timeline = [TimelineEvent('private user text', 0)]
        self.patrol.observe(0, self.task, [])
        review = self.patrol.decide(180, 1, self.task)
        self.assertIn('阶段未推进', review.reason)
        self.assertTrue(review.observe_only)
        self.assertNotIn('private', review.context)

    def test_effort_uses_active_signals_even_at_periodic_boundary(self):
        passive = self.patrol.decide(180, 0, self.task)
        self.assertTrue(passive.observe_only)
        self.assertEqual(passive.effort, 'low')
        active = self.patrol.decide(180, 30, self.task)
        self.assertIn('定期巡检', active.reason)
        self.assertFalse(active.observe_only)
        self.assertEqual(active.effort, 'medium')

    def test_two_real_interventions_escalate_only_within_one_stage(self):
        for t, acted in [(30, None), (60, False), (240, True), (270, True)]:
            check = self.patrol.decide(t, t, self.task)
            self.assertEqual(check.effort, 'medium')
            self.patrol.checked(t, check, acted)
        self.assertEqual(self.patrol.decide(300, 60, self.task).effort, 'high')
        self.assertEqual(self.patrol.decide(450, 0, self.task).effort, 'low')
        self.task.timeline.append(TimelineEvent('领取电台奖励', 450))
        self.patrol.observe(450, self.task, [])
        self.assertEqual(self.patrol.decide(480, 30, self.task).effort, 'medium')
        self.assertEqual(self.patrol.checks, 3)

    def test_recovery_is_cleared_on_visual_change_and_restart(self):
        for start in (0, 120):
            for t in (start + 30, start + 60):
                self.patrol.sample(t, frame())
                review = self.patrol.decide(t, 30, self.task)
                self.assertEqual(review.effort, 'medium')
                self.patrol.checked(t, review, True)
            self.assertEqual(self.patrol.decide(start + 90, 30, self.task).effort, 'high')
            if not start:
                self.patrol.sample(100, frame(170))
            else:
                self.patrol.reset(220)
            self.assertEqual(self.patrol.decide(start + 130, 30, self.task).effort, 'medium')
        self.assertEqual(self.patrol.checks, 4)
        new_attempt = Patrol(self.cfg, 300)
        self.assertEqual(new_attempt.decide(330, 30, self.task).effort, 'medium')
        self.assertEqual(new_attempt.checks, 0)

    def test_read_only_protection_takes_priority_over_escalation(self):
        self.task.game = 'ef'
        self.patrol.observe(0, self.task, [event('Starting', 'VisitFriendsMain', 1)])
        for now in (30, 60):
            self.patrol.checked(now, self.patrol.decide(now, 30, self.task), True)
        self.assertEqual(self.patrol.decide(90, 30, self.task).effort, 'high')
        self.task.subtask_status['协议空间'] = 'running'
        guarded = self.patrol.decide(240, 180, self.task)
        self.assertTrue(guarded.observe_only)
        self.assertEqual(guarded.effort, 'low')
        self.assertIn('协议空间保护', guarded.reason)

    def test_effect_verification_never_manufactures_completion(self):
        self.patrol.sample(20, frame())
        review = self.patrol.decide(30, 30, self.task)
        self.patrol.checked(30, review, True)
        self.assertIsNone(self.patrol.decide(55, 55, self.task))
        self.assertIn('有变化', self.patrol.sample(60, frame(140)))
        self.assertEqual((self.task.status, self.task.progress), (Status.RUNNING, 0))

    def test_prior_stage_protection_ignores_plans_and_late_old_records(self):
        self.task.game = 'ef'
        self.patrol.observe(0, self.task, ['任务[0]: entry=ProtocolSpaceSchedule',
                                           event('Starting', 'VisitFriendsMain', 1)])
        self.assertFalse(self.patrol.protocol)
        self.patrol.observe(2, self.task, [event('Starting', 'ProtocolSpaceSchedule', 2, second=2)])
        self.patrol.observe(10, self.task, [event('Starting', 'VisitFriendsMain', 1, second=1)])
        self.assertTrue(self.patrol.protocol)
        self.assertIsNone(self.patrol.decide(120, 120, self.task))
        self.patrol.observe(130, self.task, [event('Starting', 'DailyRewardStart', 3, second=4)])
        self.assertFalse(self.patrol.protocol)
        self.assertFalse(self.patrol.decide(170, 40, self.task).observe_only)

    def test_fallback_protocol_guard_without_task_identity(self):
        self.task.game = 'ef'
        self.task.subtask_status['协议空间'] = 'running'
        self.patrol.observe(0, self.task, [])
        self.assertIsNone(self.patrol.decide(60, 60, self.task))
        self.assertTrue(self.patrol.decide(180, 180, self.task).observe_only)

    def test_battle_garden_and_nte_update_are_observation_only(self):
        for game, line in [('ww', 'BaseCombatTask:switch_next_char end 0.064s'),
                           ('ww', 'GardenTask:点击 garden_next_day'),
                           ('nte', 'LauncherTask:Game update is in progress')]:
            self.task.game = game
            for t in range(0, 181, 10):
                self.patrol.observe(t, self.task, [line])
                self.patrol.sample(t, frame())
                if t < 180:
                    self.assertIsNone(self.patrol.decide(t, 0, self.task))
            self.assertTrue(self.patrol.decide(180, 0, self.task).observe_only)
            self.patrol.reset(0)

    def test_coalesce_same_wait_but_allow_new_repetition(self):
        self.patrol.sample(0, frame())
        self.patrol.sample(20, frame())
        self.patrol.checked(30, self.patrol.decide(30, 30, self.task), False)
        self.patrol.sample(40, frame())
        self.patrol.sample(60, frame())
        self.assertIsNone(self.patrol.decide(60, 60, self.task))
        for t in range(60, 121, 5):
            self.patrol.observe(t, self.task, [waiting(t)])
        self.assertIn("日志重复", self.patrol.decide(120, 0, self.task).reason)

    def test_maafw_quiet_phases_share_budget(self):
        self.task.game = 'ef'
        self.patrol.observe(0, self.task, [event('Starting', 'VisitFriendsMain', 1)])
        self.patrol.checked(30, self.patrol.decide(30, 30, self.task), False)
        self.patrol.observe(60, self.task, [event('Starting', 'AutoSellMain', 2, second=5)])
        self.assertIsNone(self.patrol.decide(90, 30, self.task))
        self.assertIsNotNone(self.patrol.decide(210, 150, self.task))

    def test_skipped_capture_spends_no_request_and_obeys_cooldown(self):
        self.patrol.checked(30, self.patrol.decide(30, 30, self.task), None)
        self.assertEqual(self.patrol.checks, 0)
        self.assertIsNone(self.patrol.decide(50, 50, self.task))
        self.assertIsNotNone(self.patrol.decide(60, 60, self.task))

    def test_cooldown_and_limit_survive_restart(self):
        self.cfg.update(ai_max_attempts=2)
        review = self.patrol.decide(40, 40, self.task)
        self.patrol.checked(40, review, False)
        self.patrol.reset(45)
        self.assertIsNone(self.patrol.decide(55, 50, self.task))
        self.assertIsNone(self.patrol.decide(245, 0, self.task))
        self.patrol.checked(250, self.patrol.decide(250, 40, self.task), False)
        self.assertIsNone(self.patrol.decide(550, 110, self.task))


class InputChecks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = normalize_config({'enable_ai_assist': True, 'okww_log_dir': str(self.root)})
        self.log = self.root / 'ok-script.log'
        self.log.write_text(waiting(0) + '\n', encoding='utf8')
        self.desktop = Mock()
        self.desktop.ai_target.return_value = (10, (0, 0, 400, 200))
        self.ai = AIAssistant(self.cfg, self.desktop, Mock())
        self.control = Control()
        self.input = Mock(FailSafeException=RuntimeError)
        self.enterContext(patch.dict(sys.modules, {'pydirectinput': self.input}))
        image = Image.new('RGB', (400, 200), 'white')
        image.paste('navy', (5, 10, 200, 100))
        self.grab = self.enterContext(patch('PIL.ImageGrab.grab', side_effect=lambda **kw: image.copy()))
        self.patrol = Patrol(self.cfg, 0)
        self.task = TaskResult('ww')
        for t in range(0, 61, 10):
            self.patrol.observe(t, self.task, [waiting(t)])
            if t % 20 == 0:
                self.patrol.sample(t, self.ai.sample_scene(GAMES[0]))
        self.review = self.patrol.decide(60, 0, self.task)

    def run_with(self, line=None, *, mode=None):
        def ask(frame, text, timeout, effort):
            if line:
                with self.log.open('a', encoding='utf8') as out:
                    out.write(line)
            return {'action': 'click', 'x': 45, 'y': 30}, '断线重连', '连接中断并显示重连按钮', {'tokens': 220}
        with patch.object(self.ai, 'ask', side_effect=ask):
            return self.ai.recover(GAMES[0], 'test', self.control, review=mode or self.review)

    def test_allow_only_identified_repetition_during_model_call(self):
        self.assertTrue(self.run_with(waiting(62) + '\n'))
        self.input.click.assert_called_once_with(45, 30)

    def test_real_progress_new_text_or_partial_append_cancels_input(self):
        for msg in ['DailyTask:每日任务已完成\n', 'unknown event\n', waiting(61), '1/2\n']:
            with self.subTest(msg=msg):
                self.assertFalse(self.run_with(msg))
        self.input.click.assert_not_called()

    def test_duplicate_after_rotation_cannot_be_accepted(self):
        snapshot = self.ai._log_versions(GAMES[0])
        self.log.rename(self.root / 'previous.log')
        self.log.write_text((waiting(11) + '\n') * 3, encoding='utf8')
        self.assertFalse(self.ai._still_waiting(GAMES[0], snapshot, self.review.repeats))

    def test_copy_truncate_with_repeated_suffix_cancels_input(self):
        snapshot = self.ai._log_versions(GAMES[0])
        old = self.log.read_bytes()
        self.log.write_bytes(old.replace(b'Labels', b'NextOp') + waiting(61).encode() + b'\n')
        self.assertFalse(self.ai._still_waiting(GAMES[0], snapshot, self.review.repeats))

    def test_partial_prior_line_cannot_be_joined_to_repeated_output(self):
        self.log.write_bytes(b'unread')
        self.assertFalse(self.run_with(waiting(61) + '\n'))
        self.input.click.assert_not_called()

    def test_passive_check_rejects_model_action_before_recapture(self):
        self.task.game = 'ef'
        self.patrol.observe(70, self.task, [event('Starting', 'ProtocolSpaceSchedule', 2)])
        mode = self.patrol.decide(180, 130, self.task)
        self.assertIn('协议空间保护', mode.reason)
        self.grab.reset_mock()
        self.assertFalse(self.run_with(mode=mode))
        self.grab.assert_called_once()
        self.input.click.assert_not_called()
        self.input.press.assert_not_called()
        self.assertEqual(self.ai.usage['observations'], 1)

    def test_per_request_effort_with_mocked_http_and_desktop(self):
        from gameauto.models import RunResult
        from gameauto.notifications import format_report
        from test_ai_providers import CLICK, SKIP, reply

        def check(now, idle):
            review = self.patrol.decide(now, idle, self.task)
            acted = self.ai.recover(GAMES[0], review.context, self.control, review=review)
            self.patrol.checked(now, review, acted)
            return acted

        original = self.cfg.copy()
        with patch('gameauto.ai.api_key', return_value='fake'), patch('requests.Session') as session:
            post = session.return_value.__enter__.return_value.post
            post.return_value.status_code = 200
            post.return_value.json.side_effect = [reply(x) for x in (CLICK, CLICK, SKIP, CLICK, SKIP)]
            self.assertTrue(check(60, 0))
            self.assertIsNone(check(90, 30))  # Never retry input on exactly the same screenshot.
            self.assertEqual(post.call_count, 1)
            # Slightly different frames allow a new check without advancing the stage.
            image = self.grab.side_effect()
            self.grab.side_effect = lambda **kw: image.copy()
            image.paste('blue', (0, 0, 10, 10))
            self.patrol.sample(110, self.ai.sample_scene(GAMES[0]))
            self.assertTrue(check(120, 60))
            image.paste('grey', (0, 0, 10, 10))
            self.patrol.sample(140, self.ai.sample_scene(GAMES[0]))
            self.assertFalse(check(150, 90))
            self.assertFalse(check(330, 0))  # A low-effort observation must block the proposed click.
            self.assertFalse(self.ai.recover(GAMES[0], '菜单辅助', self.control))
        bodies = [c.kwargs['json'] for c in post.call_args_list]
        self.assertEqual([b['enable_thinking'] for b in bodies], [False, False, True, False, False])
        self.assertTrue(all(b['model'] == 'qwen3-vl-plus' for b in bodies))
        self.assertEqual(self.input.click.call_count, 2)
        self.input.press.assert_not_called()
        self.assertEqual(self.ai.usage['requests'], 5)
        self.assertEqual(self.ai.usage['observations'], 1)
        self.assertEqual(self.patrol.checks, 4)
        self.assertIn('low 1 / medium 3 / high 1', format_report(RunResult(ai_usage=self.ai.usage)))
        self.assertEqual(original, self.cfg)

    def test_payload_previous_preview_and_current_original_only(self):
        from test_ai_providers import reply, SKIP
        with patch('gameauto.ai.api_key', return_value='fake'), patch('requests.Session') as session:
            post = session.return_value.__enter__.return_value.post
            post.return_value.status_code = 200
            post.return_value.json.return_value = reply(SKIP)
            self.assertFalse(self.ai.recover(GAMES[0], self.review.context, self.control, review=self.review))
        content = post.call_args.kwargs['json']['messages'][1]['content']
        images = [part for part in content if part['type'] == 'image_url']
        self.assertEqual(len(images), 2)
        self.assertTrue(all(p['image_url']['url'].startswith('data:image/jpeg;base64,') for p in images))
        self.assertNotIn('Labels.switch_account', str(content))
        self.assertNotIn('fake', str(content))


class RunnerPatrolTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.clock = Clock()
        cfg = normalize_config({'enable_ai_assist': True, 'watchdog_interval': 5,
               'okww_path': str(self.root), 'okww_log_dir': str(self.root),
               'maaend_log_dir': str(self.root), 'oknte_log_dir': str(self.root),
               'process_start_wait': 0, 'global_task_timeout': 3600})
        self.runner = TaskRunner(cfg)
        self.runner.cfg, self.runner.logger = cfg, Mock()
        self.runner.control = FastControl(clock=self.clock)
        self.process = SimpleNamespace(popen=SimpleNamespace(pid=42), members={})
        self.backend = SimpleNamespace(launch=Mock(return_value=self.process), stop_process=Mock(),
                                       sample_scene=Mock(return_value=frame()), recover=Mock(return_value=False))
        self.runner.backend = self.backend
        self.enterContext(patch('gameauto.runner.time.monotonic', self.clock))

    def write(self, name, line):
        with (self.root / name).open('a', encoding='utf8') as writer:
            writer.write(line + '\n')

    def test_long_running_protocol_space_uses_real_activity_and_ignores_repetition(self):
        def poll():
            t = int(self.clock.now)
            if not t:
                self.write('2026-10-18.log', '任务[0]: entry=ProtocolSpaceSchedule\n开始执行任务, 数量: 1')
                self.write('maafw.log', event('Starting', 'ProtocolSpaceSchedule', 1))
            if t >= 2400:
                self.write('maafw.log', event('Succeeded', 'ProtocolSpaceSchedule', 1, second=6))
                self.write('2026-10-18.log', 'kind: tasks-completed')
                return 0
            self.write('maafw.log', '[2026-10-18 17:00:02.000][INF][Px42][msg=Node.Action.Succeeded] '
                      '[details={"name":"BattleLoop","task_id":1}]')
        self.process.poll = poll
        result = self.runner._attempt(GAMES[1], '', 1, 1)
        self.assertEqual((self.clock.now, result.status, result.progress), (2400, Status.SUCCESS, 1))
        self.assertGreaterEqual(self.backend.recover.call_count, 2)
        for call in self.backend.recover.call_args_list:
            self.assertTrue(call.kwargs['review'].observe_only)
            self.assertIn('协议空间保护', call.args[1])
            self.assertEqual(call.kwargs['review'].effort, 'low')
            self.assertNotIn('画面停滞', call.args[1])
        self.assertLessEqual(self.backend.recover.call_count, self.runner.cfg['ai_max_attempts'])

    def test_default_budget_allows_recovery_after_fifty_minutes_of_protocol_space(self):
        self.assertEqual(self.runner.cfg['ai_max_attempts'], 100)
        checks = []

        def inspect(spec, context, control, *, review):
            checks.append((self.clock.now, review))
            return False

        def poll():
            t = self.clock.now
            if t == 0:
                self.write('2026-10-18.log', '任务[0]: entry=ProtocolSpaceSchedule\n'
                           '任务[1]: entry=DailyRewardStart\n开始执行任务, 数量: 2')
                self.write('maafw.log', event('Starting', 'ProtocolSpaceSchedule', 1))
            if t < 3000:
                self.write('maafw.log', '[2026-10-18 17:00:02.000][INF][Px42][msg=Node.Action.Succeeded] '
                           '[details={"name":"BattleLoop","task_id":1}]')
            elif t == 3000:
                self.write('maafw.log', event('Succeeded', 'ProtocolSpaceSchedule', 1, second=3))
                self.write('maafw.log', event('Starting', 'DailyRewardStart', 2, second=4))
            elif t == 3050:
                self.write('maafw.log', event('Succeeded', 'DailyRewardStart', 2, second=5))
                self.write('2026-10-18.log', 'kind: tasks-completed')
                return 0

        self.backend.recover.side_effect = inspect
        self.process.poll = poll
        result = self.runner._attempt(GAMES[1], '', 1, 1)
        self.assertEqual((result.status, result.progress, result.total), (Status.SUCCESS, 2, 2))
        self.assertEqual([t for t, _ in checks[:-1]], list(range(180, 3000, 180)))
        self.assertTrue(all(r.observe_only and '协议空间保护' in r.reason for _, r in checks[:-1]))
        when, review = checks[-1]
        self.assertEqual(when, 3030)
        self.assertEqual(review.effort, 'medium')
        self.assertFalse(review.observe_only)
        self.assertIn('日志静默', review.reason)

    def test_protocol_true_silence_keeps_original_30_minute_timeout(self):
        def poll():
            if not self.clock.now:
                self.write('2026-10-18.log', '任务[0]: entry=ProtocolSpaceEntry\n开始执行任务, 数量: 1')
                self.write('maafw.log', event('Starting', 'ProtocolSpaceEntry', 1))
        self.process.poll = poll
        result = self.runner._attempt(GAMES[1], '', 1, 1)
        self.assertEqual((self.clock.now, result.status), (1800, Status.TIMEOUT))
        self.assertTrue(all(c.kwargs['review'].observe_only for c in self.backend.recover.call_args_list))

    def test_steady_changing_logs_cannot_hide_stagnant_screen(self):
        def poll():
            self.write('ok-script.log', f'rendering {self.clock.now}/300')
            if self.clock.now >= 90:
                self.write('ok-script.log', 'Successfully Executed Task, Exiting Game and App!')
                return 0
        self.process.poll = poll
        result = self.runner._attempt(GAMES[2], '', 1, 1)
        self.assertEqual(result.status, Status.SUCCESS)
        self.backend.recover.assert_called_once()
        self.assertIn('画面停滞', self.backend.recover.call_args.args[1])

    def test_periodic_while_logs_move_without_repetition(self):
        self.runner.cfg.update(ai_scene_timeout=0, ai_progress_timeout=0)
        def poll():
            self.write('ok-script.log', f'counter {self.clock.now}/500')
            return 7 if self.clock.now >= 390 else None
        self.process.poll = poll
        result = self.runner._attempt(GAMES[2], '', 1, 1)
        self.assertEqual(result.status, Status.FAILED)
        self.assertEqual(self.backend.recover.call_count, 2)
        self.assertTrue(all(c.kwargs['review'].observe_only for c in self.backend.recover.call_args_list))
        self.backend.sample_scene.assert_not_called()

    def test_final_activity_at_idle_deadline_after_slow_inference_is_read_first(self):
        self.runner.cfg.update(log_timeout=65)
        self.process.poll = lambda: None
        def pending(spec, context, control, *, review):
            self.clock.now = 65
            self.write('ok-script.log', 'Successfully Executed Task, Exiting Game and App!')
            control.check()
        self.backend.recover.side_effect = pending
        result = self.runner._attempt(GAMES[2], '', 1, 1)
        self.assertEqual((self.clock.now, result.status), (65, Status.SUCCESS))
        self.backend.recover.assert_called_once()

    def test_ordinary_maafw_repeated_nodes_are_signals_only(self):
        self.runner.cfg.update(ai_scene_timeout=0)
        def poll():
            if not self.clock.now:
                self.write('2026-10-18.log', '任务[0]: entry=VisitFriendsMain\n开始执行任务, 数量: 1')
                self.write('maafw.log', event('Starting', 'VisitFriendsMain', 1))
            self.write('maafw.log', '[2026-10-18 17:00:02.000][INF][Px42][msg=Node.Recognition.Failed] '
                       '[details={"name":"RetryScreen","task_id":1}]')
            return 0 if self.clock.now >= 80 else None
        self.process.poll = poll
        result = self.runner._attempt(GAMES[1], '', 1, 1)
        self.backend.recover.assert_called_once()
        review = self.backend.recover.call_args.kwargs['review']
        self.assertIn('日志重复', review.reason)
        self.assertNotIn('RetryScreen', review.context)
        self.assertEqual((result.status, result.progress), (Status.FAILED, 0))

    def test_disabled_ai_never_samples(self):
        self.runner.cfg['enable_ai_assist'] = False
        self.process.poll = lambda: 7 if self.clock.now > 210 else None
        self.runner._attempt(GAMES[2], '', 1, 1)
        self.backend.recover.assert_not_called()
        self.backend.sample_scene.assert_not_called()
