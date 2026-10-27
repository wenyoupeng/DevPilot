"""A single, editable review starter for the prompt square."""

RETIRED_PROMPTS = ('tmc-troubleshooting', 'code-review', 'api-integration',
                   'sql-slow-query', 'regression-plan', 'release-checklist')

DEFAULT_PROMPTS = [
    ('plan-review', '审阅 Plan', '方案审阅', '粘贴方案，检查遗漏与风险，给出可执行的修改建议。', '请审阅下面的 Plan，先不要修改代码或执行部署。\n\n重点检查：目标与范围是否清楚、实现是否可行、有无关键遗漏、权限与数据安全、测试验收、上线及回滚。结合已提供的资料或现有代码给出依据，不臆造问题。\n\n请按“必须修改”和“建议优化”列出具体问题、影响和最小修改建议。没有实质问题时直接说明可以实施；证据不足时说明需要补充什么。最后给出简短结论。\n\n待审阅的 Plan：\n（在此粘贴方案）'),
]
