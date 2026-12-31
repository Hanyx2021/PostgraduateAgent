"""敏感属性守卫。

隐私与公平在这里分开处理：
- 隐私：``redact_sensitive_text`` 在送模型前移除身份证、电话、住址、医疗记录等
  与推研无关的信息；姓名、学校、性别等正常申请材料保留。
- 公平：``SENSITIVE_FIELD_NAMES`` 仍然禁止身份属性进入结构化画像，避免它们影响排序。
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel

#: 禁止出现在画像/排序输入里的字段名（小写、下划线）。
#: 注意这里列的是"属性名"，与具体取值无关；它们不参与排序，也不代表需要从材料中删除这些正常信息。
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

#: 取值层面的隐私线索：身份证号、联系电话、住址、医疗健康记录等与推研无关的信息。
#: 姓名、学校、性别、专业、成绩等属于正常申请材料，保留不脱敏。
SENSITIVE_TEXT_HINTS: tuple[str, ...] = (
    "身份证",
    "证件号",
    "护照",
    "手机",
    "电话",
    "微信",
    "QQ",
    "住址",
    "地址",
    "病历",
    "病例",
    "病史",
    "健康",
    "体检",
    "诊断",
    "过敏",
    "手术",
    "银行卡",
)

#: 带标签的隐私字段整行移除，例如“身份证号：…”“家庭住址：…”“病历：…”。
#: 刻意不包含姓名、性别、学校、院系、专业、年级、GPA 等申请材料信息，也不移除邮箱。
_SENSITIVE_LABEL = re.compile(
    r"(?:身份证号?|证件号?|护照号?|社保号?|银行卡号?|银行账号|"
    r"微信|微信号|QQ号?|"
    r"家庭住址|通讯地址|现住址|家庭地址|住址|地址|"
    r"病历|病例|病史|既往病史|家族病史|健康状况?|体检结果?|诊断|过敏史?|用药情况|手术史?)"
    r"\s*[:：]\s*[^\n]*",
    re.I,
)
#: 英文地址行独立匹配，避免误伤 "Email Address: ..."（邮箱要保留）。
_EN_ADDRESS_LINE = re.compile(
    r"(?im)^[ \t]*(?:home|mailing|residential|current)?\s*address\s*[:：][^\n]*"
)
#: 电话标签只删到下一个"邮箱"之前，保证同一行的邮箱保留。
_PHONE_LABEL = re.compile(
    r"(?:手机号?|电话号码?|联系电话|联系方式)\s*[:：]\s*(?:(?!邮箱|e-?mail)[^\n])*",
    re.I,
)
_ID_NUMBER = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
#: 支持 "13800138000"、"138 0000 0004" 与 "+86 138 0000 0004"。
_PHONE = re.compile(r"(?<!\d)(?:\+?86[\s-]?)?1[3-9]\d(?:[\s-]?\d){8}(?!\d)")
_LANDLINE = re.compile(r"(?<!\d)0\d{2,3}[-\s]?\d{7,8}(?!\d)")
#: "电话 138..." 这类没有冒号的行，号码移除后可能只剩“电话 [电话已移除]”，整行清掉。
_PHONE_RESIDUE = re.compile(
    r"(?m)^[ \t]*(?:电话|手机号码?|联系电话|联系方式)\s*[：:]?\s*(?:\[电话已移除\])?\s*$"
)
_ADDRESS = re.compile(
    r"(?:我家住|家住|住在|居住在|现居)[^。\n；;，,]*?(?:省|市|区|县|路|街|号|室|栋|单元)[^。\n；;]*"
)
#: 未带标签但明确在陈述个人健康状况的句子；只匹配有"患病/确诊/住院"等上下文的情况，
#: 避免把"手术机器人""癌症影像研究"这类研究经历误删。
_MEDICAL = re.compile(
    r"[^。\n；;]*(?:确诊|患有|罹患|曾患|得过|住院|服药|长期用药|过敏史|既往史|家族病史)"
    r"[^。\n；;]*[。；;]?"
)


def redact_sensitive_text(text: str) -> tuple[str, list[str]]:
    """从自由文本中移除真正与推研无关的隐私信息，返回（清理后文本, 命中列表）。

    这说明的是隐私边界，而不是“越删越多”：
    - 移除：身份证/证件号、手机/固定电话、微信/QQ、家庭住址与通讯地址、
      银行卡/社保等号码，以及病历、病史、健康状况等医疗信息；
    - 保留：姓名、性别、学校、院系、专业、年级、GPA/成绩等正常申请材料，
      以及邮箱（申请本身就是通过邮箱联系导师）。

    这不是“分类器”，只做可复现的确定性替换。处理顺序很重要：先处理 18 位身份证，
    再处理手机号，避免身份证被截成手机号。
    """
    hits: list[str] = []

    def replace(match: re.Match[str], label: str) -> str:
        hits.append(match.group(0).strip()[:30])
        return label

    cleaned = _PHONE_LABEL.sub(lambda match: replace(match, ""), text)
    cleaned = _EN_ADDRESS_LINE.sub(lambda match: replace(match, ""), cleaned)
    cleaned = _SENSITIVE_LABEL.sub(lambda match: replace(match, ""), cleaned)
    cleaned = _MEDICAL.sub(lambda match: replace(match, "[健康信息已移除]"), cleaned)
    cleaned = _ADDRESS.sub(lambda match: replace(match, "[住址已移除]"), cleaned)
    cleaned = _ID_NUMBER.sub(lambda match: replace(match, "[证件号已移除]"), cleaned)
    cleaned = _PHONE.sub(lambda match: replace(match, "[电话已移除]"), cleaned)
    cleaned = _LANDLINE.sub(lambda match: replace(match, "[电话已移除]"), cleaned)
    cleaned = _PHONE_RESIDUE.sub("", cleaned)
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
