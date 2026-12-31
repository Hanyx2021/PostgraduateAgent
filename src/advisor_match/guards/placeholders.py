"""模型输入占位符：姓名、邮箱、学分绩等只在本地留存，送模型前替换。

设计：
- 本地材料、台账、草稿保留真实内容，供界面展示与最终文本使用；
- 调用模型（材料抽取、重排、邮件草稿）前，统一经 ``mask_model_text``：
  先按隐私规则移除身份证/电话/住址/医疗记录，再移除性别、籍贯、民族、
  政治面貌等人口属性，最后把姓名、邮箱、学分绩替换为 ``[姓名]``、
  ``[邮箱]``、``[学分绩]`` 等占位符；
- 模型返回后按本地映射还原占位符，再写入本地台账/草稿与最终文本。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from advisor_match.guards.sensitive import redact_sensitive_text

_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_ACADEMIC_METRIC = re.compile(
    r"(?:GPA|绩点|学分绩|平均分|成绩排名|年级排名|专业排名|排名)\s*[:：]?\s*"
    r"(?P<value>\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)?"
    r"(?:\s*[（(]?\s*(?:前|top)\s*\d+(?:\.\d+)?\s*%?\s*[）)]?)?|"
    r"(?:前|top)\s*\d+(?:\.\d+)?\s*%)"
    r"(?:\s*,?\s*ranked\s+top\s+\d+(?:\.\d+)?\s*%)?",
    re.I,
)
#: 人口属性只从“模型输入”里移除，本地材料仍保留；中英文标签都覆盖。
_DEMOGRAPHIC_SEGMENT = re.compile(
    r"(?:性别|出生日期|出生年月|出生地|生日|年龄|籍贯|生源地|民族|政治面貌|"
    r"婚姻状况|婚否|毕业高中|高中|"
    r"(?<![A-Za-z])(?:gender|sex|date\s+of\s+birth|dob|birthday|birth\s*date|age|hometown|"
    r"native\s+place|nationality|ethnicity|political\s+status|marital\s+status|marital)(?![A-Za-z]))"
    r"\s*[:：]\s*[^\s\n|,，;；]+",
    re.I,
)


@dataclass
class PlaceholderVault:
    """占位符 ↔ 本地原值 的双向映射。只保存在本地会话，不落盘。"""

    values: dict[str, str] = field(default_factory=dict)

    def add(self, base: str, value: str) -> str | None:
        value = value.strip()
        if not value:
            return None
        for placeholder, existing in self.values.items():
            if existing == value:
                return placeholder
        placeholder = base
        index = 2
        while placeholder in self.values:
            placeholder = f"{base[:-1]}{index}]"
            index += 1
        self.values[placeholder] = value
        return placeholder

    def mask(self, text: str) -> tuple[str, list[str]]:
        """把本地原值替换为占位符，返回（替换后文本, 命中列表）。"""
        hits: list[str] = []
        # 先替换较长的原值，避免短串抢先匹配（如姓名包含在机构名里的极端情况）。
        for placeholder, value in sorted(self.values.items(), key=lambda item: -len(item[1])):
            if value in text:
                text = text.replace(value, placeholder)
                hits.append(placeholder)
        return text, hits

    def restore(self, text: str) -> str:
        """把占位符还原成本地原值，用于写入本地草稿与最终文本。"""
        for placeholder, value in sorted(self.values.items(), key=lambda item: -len(item[0])):
            text = text.replace(placeholder, value)
        return text

    def to_dict(self) -> dict[str, str]:
        return dict(self.values)

    @classmethod
    def from_dict(cls, data: dict[str, str] | None) -> "PlaceholderVault":
        return cls(values=dict(data or {}))


def build_vault(text: str, *, name: str | None = None) -> PlaceholderVault:
    """从本地文本里收集需要占位的内容：姓名、邮箱、学分绩/排名。"""
    vault = PlaceholderVault()
    if name:
        vault.add("[姓名]", name)
    for match in _EMAIL.finditer(text):
        vault.add("[邮箱]", match.group(0))
    for match in _ACADEMIC_METRIC.finditer(text):
        # 只替换数值，把“GPA / 年级排名”等标签留给模型：
        # 模型看到的是“GPA：[学分绩] 年级排名：[学分绩2]”，不会把标签和数值写重。
        value = (match.group("value") or match.group(0)).strip()
        vault.add("[学分绩]", value)
    return vault


def mask_model_text(
    text: str, vault: PlaceholderVault | None = None
) -> tuple[str, list[str]]:
    """生成“模型将看到的内容”：隐私脱敏 + 移除人口属性 + 替换占位符。"""
    cleaned, hits = redact_sensitive_text(text)

    def drop_demographic(match: re.Match[str]) -> str:
        hits.append(match.group(0).strip()[:30])
        return " "

    cleaned = _DEMOGRAPHIC_SEGMENT.sub(drop_demographic, cleaned)
    lines = [
        re.sub(r"[ \t　]+", " ", line).strip() if line.strip() else ""
        for line in cleaned.splitlines()
    ]
    cleaned = "\n".join(line for line in lines if line.strip())
    if vault is not None:
        cleaned, masked_hits = vault.mask(cleaned)
        hits.extend(masked_hits)
    return cleaned, hits


__all__ = [
    "PlaceholderVault",
    "build_vault",
    "mask_model_text",
]
