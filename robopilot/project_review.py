import json

from .privacy import unique_keys
from .project_report import EVIDENCE, PUBLIC_LABELS
from .tools import Tool


PAGE = 40
LINKS = 12


def pages(items, size):
    return (len(items) + size - 1) // size


def segment(items, page, size):
    return items[(page - 1) * size:page * size]


class Catalog:
    def __init__(self, facts):
        self.facts = facts
        self.codes = list(facts)
        self.count = pages(self.codes, PAGE)
        self.link_pages = {code: pages(item["引用"], LINKS) for code, item in facts.items()}

    def overview(self, page):
        rows = {}
        for code in segment(self.codes, int(page), PAGE):
            item = self.facts[code]
            rows[code] = [item["范围"], *item["线索"][:3]]
        return {"页码": int(page), "总页数": self.count, "模块": rows}

    def detail(self, module):
        item = self.facts[module]
        return {**item, "引用": item["引用"][:LINKS], "引用页数": self.link_pages[module]}

    def links(self, module, page):
        return {"引用": segment(self.facts[module]["引用"], int(page), LINKS),
                "页码": int(page), "总页数": self.link_pages[module]}

    def preview(self, page):
        if not 1 <= page <= self.count:
            return f"预览页码应为 1 到 {self.count}，未联网。"
        lines = [f"### 在线复核预览 · 未联网 · 第 {page}/{self.count} 页",
                 f"共 {len(self.codes)} 个模块。用 /project preview 页码 翻页。"
                 "模型先收到第一页编号、范围及每个模块前三条线索，可按需查询其他页、操作特征与引用。"
                 "仅 /project ai 会重新扫描并联网，可能计费。"]
        for code in segment(self.codes, page, PAGE):
            item = self.facts[code]
            row = [item["范围"], *item["线索"], *item["操作特征"]]
            if item["引用"]:
                row.append("引用 " + "、".join(item["引用"]))
            lines.append(f"- **{code}**　" + " · ".join(row))
        return "\n\n".join(lines[:2]) + "\n\n" + "\n".join(lines[2:])

    def request(self):
        question = (
            "按匿名模块编号复核强化学习项目。概览每个模块最多三条线索，inspect_module 查完整线索和前12条引用。"
            "若有后续页，用 list_modules 查询模块页、inspect_links 查询引用页。"
            "只返回 JSON 对象，唯一字段 claims 为至多12个对象组成的数组。"
            "每项只含 module、label、strength 三个字符串，依次填模块编号、原始技术标签和证据类型。"
            "仅选已看到的入口关联线索，源码调用用 call，结构推断用 pattern，仅见导入用 import。"
            "证据不足返回空数组。不输出其他内容。\n"
            + json.dumps(self.overview(1), ensure_ascii=False))
        spec = {"type": "string", "maxLength": 5}
        if self.count == 1:
            spec["enum"] = self.codes
        tools = {"inspect_module": Tool(self.detail, "按编号查看模块线索、操作特征和引用", {"module": spec},
                                        accepts=lambda module: module in self.facts)}
        if self.count > 1:
            tools["list_modules"] = Tool(self.overview, "按页查看模块索引", {
                "page": {"type": "string", "enum": [str(i) for i in range(1, self.count + 1)]}})
        if any(n > 1 for n in self.link_pages.values()):
            tools["inspect_links"] = Tool(
                self.links, "按模块编号和页码查询引用，每页12条", {"module": spec, "page": {"type": "string", "maxLength": 3}},
                accepts=lambda module, page: page.isascii() and page.isdecimal() and not page.startswith("0")
                and int(page) <= self.link_pages.get(module, 0))
        return question, tools

    def _shown(self, evidence):
        rows = self.overview(1)["模块"]
        for (name, args), data in evidence.items():
            if "错误" in data:
                continue
            if name == "list_modules":
                rows.update(data["模块"])
            elif name == "inspect_module":
                rows[json.loads(args)["module"]] = [data["范围"], *data["线索"]]
        return rows

    def verified(self, review, ids):
        try:
            response = json.loads(review["answer"], object_pairs_hook=unique_keys)
            if not isinstance(response, dict) or response.keys() != {"claims"}:
                raise ValueError
            claims = response["claims"]
            if not isinstance(claims, list) or len(claims) > 12:
                raise ValueError
            if not claims:
                return "模型未给出可核验的结论，以下为本地报告。"
            paths = {code: path for path, code in ids.items()}
            rows = self._shown(review["evidence"])
            lines = []
            for claim in claims:
                if not isinstance(claim, dict) or claim.keys() != {"module", "label", "strength"}:
                    raise ValueError
                code, label, strength = claim["module"], claim["label"], claim["strength"]
                if label not in PUBLIC_LABELS or strength not in ("call", "pattern", "import"):
                    raise ValueError
                signal = EVIDENCE[strength] + " " + label
                item = self.facts[code]
                if item["范围"] != "入口关联" or signal not in item["线索"] or signal not in rows[code][1:]:
                    raise ValueError
                lines.append(f"- {code} `{paths[code]}`　{signal}")
            return "### 在线复核 · 已核验静态线索\n\n" + "\n".join(dict.fromkeys(lines))
        except (TypeError, ValueError, KeyError, RecursionError):
            return "模型结论未通过证据核验，已隐藏。以下仅展示本地报告。"
