"""Public 6.1.3 level encoding; internal Java enum names are mapped at I/O."""

LEVEL_CONVENTION = 'external-6.1.3-threat-level-v1'
NORMAL_LEVEL = 5
HIGHEST_LEVEL = 1
LEVEL_LABELS = {
    '1': '超严重威胁', '2': '严重威胁', '3': '中等威胁',
    '4': '轻微威胁', '5': '正常',
}
