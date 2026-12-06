import os
os.environ['RUN_SCHEDULER'] = '0'
os.environ['DB_PATH'] = ':memory:'

from app import format_time, valid_timezone


def test_timezone_names():
    assert valid_timezone('Asia/Shanghai')
    assert not valid_timezone('Not/A_Timezone')


def test_epoch_displays_in_shanghai():
    # 2026-01-01 00:00:00 UTC -> 08:00:00 Shanghai
    assert format_time(1767225600, 'Asia/Shanghai') == '2026-01-01 08:00:00'
