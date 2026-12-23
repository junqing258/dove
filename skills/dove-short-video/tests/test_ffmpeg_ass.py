import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import dove


def test_missing_ass_filter_reports_actionable_error():
    with patch('dove.subprocess.run') as run:
        run.return_value.stdout = 'Filters:\n T.. scale V->V Scale the input\n'
        with pytest.raises(ValueError, match='ASS.*ffmpeg-full'):
            dove.require_ass_filter()


def test_available_ass_filter_is_accepted():
    with patch('dove.subprocess.run') as run:
        run.return_value.stdout = 'Filters:\n ... ass V->V Render ASS subtitles\n'
        dove.require_ass_filter()


def test_local_ffmpeg_used_when_default_lacks_ass(tmp_path, monkeypatch):
    local = tmp_path / 'outputs' / '.tools' / 'ffmpeg' / 'bin' / 'ffmpeg'
    local.parent.mkdir(parents=True)
    local.touch()
    monkeypatch.setattr(dove, 'ROOT', tmp_path)
    monkeypatch.setenv('PATH', '/usr/bin')
    with patch('dove.subprocess.run') as run:
        run.side_effect = [
            __import__('types').SimpleNamespace(stdout=' .. scale V->V scale'),
            __import__('types').SimpleNamespace(stdout=' .. ass V->V subtitles'),
        ]
        dove.require_ass_filter()
    assert __import__('os').environ['PATH'].split(':')[0] == str(local.parent)
