"""故障现场暂存与报告分级；只使用已有画面，不控制设备或修改刷取状态。"""
from collections import Counter
from copy import deepcopy
import io
import weakref

from PIL import Image


TERMINAL_TAGS = frozenset((
    'refresh_unconfirmed', 'purchase_unconfirmed', 'network_unavailable',
    'fast_recover_fail', 'recover_fail', 'refresh_fail', 'worker_error',
    'console_error', 'dryrun_capture_fail', 'run_failed',
))


def family_for(tag):
    if tag.startswith(('scan_', 'scroll_')):
        return 'scan'
    if tag.startswith(('refresh_', 'fast_refresh_')):
        return 'refresh'
    if tag.startswith(('return_lobby_', 'enter_shop_', 'wait_announcement_',
                       'soft_recover_', 'ensure_ready_')) or tag == 'restart_game':
        return 'navigation'
    return 'other'


class IncidentSnapshot:
    def __init__(self, tag, at, stats, frames, context):
        self.data = deepcopy(dict(tag=tag, at=at, stats=stats, context=context))
        self.frames = []
        seen = set()
        for role, image, captured_at in frames:
            if image is None or id(image) in seen:
                continue
            seen.add(id(image))
            stream = io.BytesIO()
            image.save(stream, format='PNG')
            self.frames.append((role, stream.getvalue(), captured_at))

    def images(self, prefix):
        frames = []
        for role, data, captured_at in self.frames:
            with Image.open(io.BytesIO(data)) as image:
                frames.append((prefix + '_' + role, image.convert('RGB'), captured_at))
        return frames


class IncidentGroup:
    def __init__(self, first):
        self.first = first
        self.latest = first
        self.occurrences = 0
        self.last_episode = None
        self.recovered = 0
        self.tags = Counter()
        self.reasons = Counter()
        self._reason_episodes = {}
        self.dirty = True

    def add(self, snapshot, episode):
        self.latest = snapshot
        self.tags[snapshot.data['tag']] += 1
        reason = snapshot.data['context'].get('error_reason') or family_for(snapshot.data['tag'])
        if self._reason_episodes.get(reason) != episode:
            self.reasons[reason] += 1
            self._reason_episodes[reason] = episode
        self.dirty = True
        if self.last_episode != episode:
            self.occurrences += 1
            self.last_episode = episode

    def summary(self):
        return dict(occurrences=self.occurrences, recovered=self.recovered, reasons=dict(self.reasons),
                    tags=dict(self.tags), first=self.first.data, latest=self.latest.data)

    @property
    def repeated(self):
        return max(self.reasons.values(), default=0) >= 3


class Diagnostics:
    def __init__(self, writer):
        # 避免核心→诊断→核心的引用环延迟窗口与回调回收。
        self._writer = (weakref.WeakMethod(writer) if getattr(writer, '__self__', None) is not None
                        else lambda:writer)
        self.groups = {}
        self.terminal = None
        self.terminal_first = None
        self.episode = 0
        self.active = set()
        self.outcome = None

    def writer(self, *args):
        callback = self._writer()
        return callback(*args) if callback is not None else None

    def note(self, snapshot):
        tag = snapshot.data['tag']
        if tag in TERMINAL_TAGS:
            if self.terminal is None:
                first = next(iter(self.groups.values())).first if self.groups else snapshot
                self.terminal = IncidentGroup(first)
                self.terminal_first = snapshot
            # 同一次未确认购买会在异常处理与停止收尾中再次检查，不重复累计。
            if tag not in self.terminal.tags:
                self.terminal.add(snapshot, self.episode)
            self._emit('terminal', self.terminal, terminal=True)
            return
        family = family_for(tag)
        group = self.groups.setdefault(family, IncidentGroup(snapshot))
        group.add(snapshot, self.episode)
        self.active.add(family)
        if group.repeated:
            self._emit(family, group)

    def recovered(self):
        """一次恢复链结束；其中的多个导航失败只算一次异常。"""
        if not self.active:
            return
        groups = [self.groups[family] for family in self.active]
        self.active.clear()
        self.episode += 1
        for group in groups:
            group.recovered += 1
            group.dirty = True
        for group in groups:
            if group.repeated:
                self._emit(family_for(group.latest.data['tag']), group)

    def finish(self, status, reason, snapshot):
        outcome = dict(status=status, reason=reason)
        pending = [group for group in self.groups.values() if group.repeated]
        if self.terminal is not None:
            pending.append(self.terminal)
        if self.outcome == outcome and not any(group.dirty for group in pending):
            return
        self.outcome = outcome
        if status == 'failed' and self.terminal is None:
            self.note(snapshot())
        elif self.terminal is not None:
            self._emit('terminal', self.terminal, terminal=True)
        for family, group in self.groups.items():
            if group.repeated:
                self._emit(family, group)

    def _emit(self, family, group, terminal=False):
        group.dirty = True
        context = dict(group.latest.data['context'],
            severity='terminal' if terminal else 'repeated', family=family,
            occurrences=group.occurrences, recovered=group.recovered,
            reasons=dict(group.reasons),
            tags=dict(group.tags), first=group.first.data, latest=group.latest.data,
            outcome=self.outcome,
            latest_screenshot_unavailable=not group.latest.frames)
        if terminal:
            context['related'] = {key:value.summary() for key, value in self.groups.items()}
            context['failure'] = self.terminal_first.data
        frames = group.first.images('first')
        if terminal and self.terminal_first not in (group.first, group.latest):
            frames.extend(self.terminal_first.images('failure'))
        if group.latest is not group.first:
            frames.extend(group.latest.images('latest'))
        result = self.writer(family, group.latest.data['stats'], frames, context, terminal)
        group.dirty = not bool(result)
