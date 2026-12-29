from html import escape
from pathlib import Path
import re

from markdown_it import MarkdownIt

from robopilot.lessons import chapters


ROOT = Path(__file__).resolve().parents[1]
GROUPS = ("从输入到模型", "工具、规划与记忆", "诊断与训练", "部署、验证与面试")


def render():
    md = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")
    template = (ROOT / "tools/course.html").read_text(encoding="utf-8")
    nav, content = [], []
    for i, (title, body) in enumerate(chapters(), 1):
        name = escape(title)
        group = GROUPS[(i - 1) // 5]
        if i % 5 == 1:
            nav.append(f'<h2>{group}</h2>')
        nav.append(f'<a href="#ch{i}"><b>{i:02d}</b>{name}</a>')
        article = md.render(body)
        for url in re.findall(r'href="([^"]+)"', article):
            target = (ROOT / "docs" / url).resolve()
            if not target.is_relative_to(ROOT) or not target.is_file() or target.suffix not in (
                    ".md", ".py", ".sh", ".txt", ".dockerignore") and target.name not in ("Dockerfile", ".dockerignore"):
                raise ValueError("课程中的链接未指向项目文件")
            article = article.replace(f'href="{url}"', f'href="../{target.relative_to(ROOT).as_posix()}" target="_blank" rel="noopener"')
        content.append(f'<article id="ch{i}"><div class="kicker">第 {i:02d} 章　/　{group}</div>'
                       f'<h1>{name}</h1>{article}</article>')
    return template.replace("{{TOC}}", "\n".join(nav)).replace("{{COURSE}}", "\n".join(content))


def main():
    output = ROOT / "dist/RoboPilot-Guide.html"
    if output.resolve() != output:
        raise ValueError("请选择项目内的普通输出文件")
    output.parent.mkdir(exist_ok=True)
    page = render()
    if output.exists() and not output.read_text(encoding="utf-8").startswith("<!doctype html>\n<html lang=\"zh-CN\" data-robopilot-course"):
        raise FileExistsError("保留已有文件，请检查目标位置")
    output.write_text(page, encoding="utf-8")
    print(output.name)


if __name__ == "__main__":
    main()
