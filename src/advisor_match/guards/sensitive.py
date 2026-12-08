"""敏感属性守卫。

原则：不是"生成时不看敏感属性"，而是"数据结构里根本没有这些字段"。
前者依赖提醒，后者依赖权限与类型系统（幻灯片 5 的"关键限制由程序执行"）。
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel

#: 禁止出现在任何进入模型的画像里的字段名（小写、下划线）。
#: 注意这里列的是"属性名"，与具体取值无关。
SENSITIVE_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "name",
        "full_name",
        "student_name",
        "real_name",
        "gender",
        "sex",
        "birth",
        "birthday",
        "birth_date",
        "age",
        "hometown",
        "native_place",
        "province",
        "school",
        "school_name",
        "university",
        "university_name",
        "undergrad_school",
        "college",
        "college_name",
        "major",
        "major_name",
        "ethnicity",
        "nationality",
        "politics",
        "id_number",
        "phone",
        "phone_number",
        "mobile",
        "email",
        "email_address",
        "wechat",
        "address",
        "home_address",
    }
)

#: 取值层面的敏感线索：自由文本里出现的院校名、籍贯等由
#: ``redact_sensitive_text`` 处理，而不是靠字段检查。
SENSITIVE_TEXT_HINTS: tuple[str, ...] = (
    "中学",
    "高中",
    "籍贯",
    "生源地",
    "性别",
    "出生",
    "身份证",
    "手机",
    "电话",
    "邮箱",
    "微信",
    "住址",
    "学校",
    "院校",
    "大学",
    "学院",
    "学分绩",
)

#: 带标签的敏感字段整行移除，例如“姓名：张三”“性别：女”“GPA：3.8”。
_SENSITIVE_LABEL = re.compile(
    r"(?:姓名|名字|性别|出生日期|出生年月|生日|年龄|籍贯|生源地|民族|政治面貌|"
    r"身份证号?|证件号?|手机号?|电话号码?|联系电话|联系方式|邮箱|电子邮箱|"
    r"微信|微信号|QQ号?|家庭住址|通讯地址|现住址|地址|"
    r"学校|院校|毕业院校|院系|学院|专业|年级|GPA|绩点|学分绩|成绩排名)"
    r"\s*[:：]\s*[^\n]*",
    re.I,
)
_SCHOOL = re.compile(r"[一-龥]{2,12}(?:大学|学院|中学|高中)(?!生|部)")
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_ID_NUMBER = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


def redact_sensitive_text(text: str) -> tuple[str, list[str]]:
    """从自由文本中移除直接标识与常见的准标识，返回（清理后文本, 命中列表）。

    这不是“分类器”，只做可复现的确定性替换：
    - 带标签的字段整行删除（姓名、性别、籍贯、学校、GPA 等）；
    - 未带标签但形如“XX大学/学院/中学”的院校名替换为占位符；
    - 邮箱、身份证号、手机号替换为占位符。

    处理顺序很重要：先处理 18 位身份证，再处理手机号，避免身份证被截成手机号。
    """
    hits: list[str] = []

    def replace(match: re.Match[str], label: str) -> str:
        hits.append(match.group(0).strip()[:30])
        return label

    cleaned = _SENSITIVE_LABEL.sub(lambda match: replace(match, ""), text)
    cleaned = _SCHOOL.sub(lambda match: replace(match, "[学校已移除]"), cleaned)
    cleaned = _ID_NUMBER.sub(lambda match: replace(match, "[证件号已移除]"), cleaned)
    cleaned = _EMAIL.sub(lambda match: replace(match, "[邮箱已移除]"), cleaned)
    cleaned = _PHONE.sub(lambda match: replace(match, "[电话已移除]"), cleaned)
    return cleaned, hits


def find_sensitive_text(text: str) -> list[str]:
    """返回自由文本中会被移除的敏感片段。"""
    return redact_sensitive_text(text)[1]


def assert_no_sensitive_fields(model: BaseModel | Any, *, path: str = "") -> None:
    """递归检查模型（及嵌套模型/列表/字典）中是否存在敏感字段。

    发现即抛 ``ValueError``——在流水线入口调用它，比在提示词里写"请不要使用"更可靠。
    注意 ``StudentProfile`` 允许 ``constraints`` 这类自由文本，但自由文本进入模型前
    必须经过 ``redact_sensitive_text`` 脱敏；本函数只负责字段名与容器结构。
    """
    if isinstance(model, BaseModel):
        for field_name in type(model).model_fields:
            dotted = f"{path}.{field_name}" if path else field_name
            if field_name.lower() in SENSITIVE_FIELD_NAMES:
                raise ValueError(f"画像中出现敏感字段：{dotted}")
            assert_no_sensitive_fields(getattr(model, field_name), path=dotted)
    elif isinstance(model, dict):
        for key, value in model.items():
            dotted = f"{path}.{key}" if path else str(key)
            if isinstance(key, str) and key.lower() in SENSITIVE_FIELD_NAMES:
                raise ValueError(f"画像中出现敏感字段：{dotted}")
            assert_no_sensitive_fields(value, path=dotted)
    elif isinstance(model, (list, tuple)):
        for index, item in enumerate(model):
            assert_no_sensitive_fields(item, path=f"{path}[{index}]")


__all__ = [
    "SENSITIVE_FIELD_NAMES",
    "SENSITIVE_TEXT_HINTS",
    "assert_no_sensitive_fields",
    "find_sensitive_text",
    "redact_sensitive_text",
]
