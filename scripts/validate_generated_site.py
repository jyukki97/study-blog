#!/usr/bin/env python3
"""Hugo 빌드 산출물의 내부 경로·앵커, SEO, 새 창 링크 안전성을 점검한다."""

from __future__ import annotations

import argparse
import json
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


REPO = Path(__file__).resolve().parents[1]
DEFAULT_PUBLIC_DIR = REPO / "public"
SITE_HOST = "jyukki.com"
IGNORED_SCHEMES = {"data", "mailto", "tel", "javascript"}


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.unsafe_blank_links: list[str] = []
        self.canonicals: list[str] = []
        self.json_ld_blocks: list[str] = []
        self.ids: list[str] = []
        self.images_without_alt: list[str] = []
        self.html_langs: list[str] = []
        self.meta_values: dict[str, list[str]] = {}
        self.titles: list[str] = []
        self._in_title = False
        self._title_parts: list[str] = []
        self._in_json_ld = False
        self._json_ld_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "html":
            self.html_langs.append(values.get("lang") or "")
        if tag == "meta":
            key = (values.get("name") or values.get("property") or "").lower()
            if key:
                self.meta_values.setdefault(key, []).append(values.get("content") or "")
        if tag == "title":
            self._in_title = True
            self._title_parts = []
        if values.get("id"):
            self.ids.append(values["id"] or "")
        if tag == "img" and "alt" not in values:
            self.images_without_alt.append(values.get("src") or "(src 없음)")
        if tag in {"a", "link"} and values.get("href"):
            self.links.append(values["href"] or "")
        if tag == "a" and values.get("target") == "_blank":
            rel_tokens = set((values.get("rel") or "").split())
            if not {"noopener", "noreferrer"}.issubset(rel_tokens):
                self.unsafe_blank_links.append(values.get("href") or "(href 없음)")
        # 반응형 이미지는 src가 정상이어도 srcset 후보 중 하나가 깨지면 화면 폭에 따라
        # 404가 발생할 수 있다. descriptor(예: "640w")를 제외하고 링크 검사에 포함한다.
        if values.get("srcset"):
            for candidate in (values["srcset"] or "").split(","):
                source = candidate.strip().split(maxsplit=1)[0]
                if source:
                    self.links.append(source)
        if tag in {"img", "script", "source", "iframe"} and values.get("src"):
            self.links.append(values["src"] or "")
        if tag == "link" and "canonical" in (values.get("rel") or "").split():
            self.canonicals.append(values.get("href") or "")
        if tag == "script" and values.get("type") == "application/ld+json":
            self._in_json_ld = True
            self._json_ld_parts = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        if self._in_json_ld:
            self._json_ld_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self.titles.append("".join(self._title_parts).strip())
            self._in_title = False
            self._title_parts = []
        if tag == "script" and self._in_json_ld:
            self.json_ld_blocks.append("".join(self._json_ld_parts).strip())
            self._in_json_ld = False
            self._json_ld_parts = []


def local_target(raw_url: str) -> str | None:
    raw_url = raw_url.strip()
    if not raw_url or raw_url.startswith(("#", "//")):
        return None
    parsed = urlsplit(raw_url)
    if parsed.scheme in IGNORED_SCHEMES:
        return None
    if parsed.scheme in {"http", "https"} and parsed.hostname not in {SITE_HOST, f"www.{SITE_HOST}"}:
        return None
    if parsed.scheme and parsed.scheme not in {"http", "https"}:
        return None
    return unquote(parsed.path or "/")


def target_exists(public_dir: Path, path: str) -> bool:
    return target_file(public_dir, path) is not None


def target_file(public_dir: Path, path: str) -> Path | None:
    """사이트 URL 경로가 가리키는 실제 산출물 파일을 반환한다."""

    relative = path.lstrip("/")
    candidates = [public_dir / relative]
    if path.endswith("/") or not Path(relative).suffix:
        candidates.append(public_dir / relative / "index.html")
    if relative.endswith(".html"):
        candidates.append(public_dir / relative.removesuffix(".html") / "index.html")
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def local_fragment_target(raw_url: str, current_file: Path, public_dir: Path) -> tuple[Path, str] | None:
    """내부 링크의 대상 HTML과 fragment를 반환한다.

    ``#section`` 같은 동일 페이지 링크도 포함한다. 외부 링크와 fragment가
    없는 링크는 검사 대상이 아니다.
    """

    raw_url = raw_url.strip()
    if not raw_url or raw_url.startswith("//"):
        return None

    parsed = urlsplit(raw_url)
    if not parsed.fragment or parsed.scheme in IGNORED_SCHEMES:
        return None
    if parsed.scheme in {"http", "https"} and parsed.hostname not in {SITE_HOST, f"www.{SITE_HOST}"}:
        return None
    if parsed.scheme and parsed.scheme not in {"http", "https"}:
        return None

    fragment = unquote(parsed.fragment)
    if not parsed.path:
        return current_file, fragment

    path = unquote(parsed.path)
    target = target_file(public_dir, path)
    return (target, fragment) if target is not None and target.suffix == ".html" else None


def json_ld_items(blocks: list[str], rel: Path, errors: list[str]) -> list[dict]:
    """JSON-LD 블록을 파싱하고 객체 목록으로 평탄화한다."""

    items: list[dict] = []
    for index, block in enumerate(blocks, start=1):
        try:
            value = json.loads(block)
        except json.JSONDecodeError as exc:
            errors.append(f"[json-ld] 파싱 실패 #{index}: {rel} ({exc.msg})")
            continue
        if isinstance(value, dict):
            items.append(value)
        elif isinstance(value, list):
            items.extend(item for item in value if isinstance(item, dict))
    return items


def json_ld_local_urls(value: object) -> list[str]:
    if isinstance(value, str):
        parsed = urlsplit(value.strip())
        if value.startswith("/") or (
            parsed.scheme in {"http", "https"}
            and parsed.hostname in {SITE_HOST, f"www.{SITE_HOST}"}
        ):
            return [value]
        return []
    if isinstance(value, dict):
        return [url for child in value.values() for url in json_ld_local_urls(child)]
    if isinstance(value, list):
        return [url for child in value for url in json_ld_local_urls(child)]
    return []


def validate_article_schema(items: list[dict], rel: Path, canonical: str, errors: list[str]) -> None:
    """글 페이지가 검색 결과에 필요한 Article 계열 JSON-LD를 갖는지 확인한다."""

    # 학습 글은 seo_schema.html에서 일반 Article 대신 TechArticle로 발행한다.
    # 이를 검사 대상에서 빼면 심화 학습 글의 canonical·날짜·작성자 누락은
    # 빌드가 성공해도 발견되지 않는다.
    article_types = {"Article", "BlogPosting", "TechArticle"}
    articles = [item for item in items if item.get("@type") in article_types]
    if not articles:
        errors.append(f"[json-ld] Article 계열 JSON-LD 없음: {rel}")
        return

    article = articles[0]
    for field in ("headline", "description", "datePublished", "dateModified", "mainEntityOfPage", "author"):
        if not article.get(field):
            errors.append(f"[json-ld] Article 필수 필드 누락 {field}: {rel}")

    entity = article.get("mainEntityOfPage")
    if isinstance(entity, dict) and entity.get("@id") and entity["@id"] != canonical:
        errors.append(f"[json-ld] mainEntityOfPage canonical 불일치: {rel}")


def validate_social_images(parser: PageParser, rel: Path, public_dir: Path, errors: list[str]) -> None:
    """SNS 공유 카드가 실제로 렌더링 가능한 내부 이미지를 가리키는지 확인한다.

    템플릿에 메타 태그가 있어도 이미지 경로가 빌드 산출물에 없으면 공유 서비스는
    빈 카드 또는 오래된 캐시를 보여 줄 수 있다. 외부 CDN 이미지는 이 검사 범위에서
    제외하되, OG와 Twitter 카드가 서로 다른 이미지를 가리키는 실수는 막는다.
    """

    og_images = [value.strip() for value in parser.meta_values.get("og:image", []) if value.strip()]
    twitter_images = [value.strip() for value in parser.meta_values.get("twitter:image", []) if value.strip()]

    if len(og_images) != 1:
        errors.append(f"[social] 유효한 og:image 메타가 1개여야 합니다: {rel} -> {og_images!r}")
        return
    if len(twitter_images) != 1:
        errors.append(f"[social] 유효한 twitter:image 메타가 1개여야 합니다: {rel} -> {twitter_images!r}")
        return
    if og_images[0] != twitter_images[0]:
        errors.append(f"[social] og:image와 twitter:image가 다릅니다: {rel}")

    local_image = local_target(og_images[0])
    if local_image is not None and not target_exists(public_dir, local_image):
        errors.append(f"[social] 없는 공유 카드 이미지 {og_images[0]!r}: {rel}")


def validate(public_dir: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    html_files = sorted(public_dir.rglob("*.html"))
    if not html_files:
        return [f"[build] HTML 산출물이 없습니다: {public_dir}"], warnings

    canonical_to_pages: dict[str, list[Path]] = {}
    article_description_to_pages: dict[str, list[Path]] = {}
    parsed_pages: dict[Path, PageParser] = {}
    for html_file in html_files:
        rel = html_file.relative_to(public_dir)
        parser = PageParser()
        try:
            parser.feed(html_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError) as exc:
            errors.append(f"[html] 읽기 실패: {rel} ({exc})")
            continue
        parsed_pages[html_file] = parser

        if rel != Path("offline.html"):
            if parser.html_langs != ["ko"]:
                errors.append(f"[seo] html lang은 'ko'여야 합니다: {rel} -> {parser.html_langs!r}")

            if len(parser.titles) != 1 or not parser.titles[0]:
                errors.append(f"[seo] 유효한 title이 1개여야 합니다: {rel} -> {parser.titles!r}")

            required_meta = ("description", "author") if rel == Path("404.html") else ("description", "author", "og:title", "og:description", "twitter:title")
            for meta_name in required_meta:
                values = parser.meta_values.get(meta_name, [])
                if len(values) != 1 or not values[0].strip():
                    errors.append(
                        f"[seo] 유효한 {meta_name} 메타가 1개여야 합니다: {rel} -> {values!r}"
                    )

            if rel == Path("404.html"):
                if parser.meta_values.get("robots") != ["noindex, follow"] or parser.canonicals:
                    errors.append(f"[seo] 404는 noindex, follow이고 canonical이 없어야 합니다: {rel}")
            else:
                validate_social_images(parser, rel, public_dir, errors)

            if rel == Path("404.html"):
                pass
            elif len(parser.canonicals) != 1:
                errors.append(f"[canonical] {len(parser.canonicals)}개 발견: {rel}")
            else:
                canonical_to_pages.setdefault(parser.canonicals[0], []).append(rel)

        schema_items = json_ld_items(parser.json_ld_blocks, rel, errors)
        # JSON-LD의 내부 URL은 HTML 링크 수집기에 잡히지 않으므로 별도 검증한다.
        for raw_url in json_ld_local_urls(schema_items):
            target = local_target(raw_url)
            if target is not None and not target_exists(public_dir, target):
                errors.append(f"[json-ld] 없는 내부 URL {raw_url!r}: {rel}")

        if parser.meta_values.get("og:type") == ["article"] and len(parser.canonicals) == 1:
            validate_article_schema(schema_items, rel, parser.canonicals[0], errors)
            # 제목이 달라도 description이 재사용되면 검색 결과와 소셜 카드가
            # 서로 다른 글을 구분하지 못할 수 있다. 목록/섹션 페이지의 공통
            # 안내문은 제외하고, 독립 article 페이지만 비교한다.
            descriptions = parser.meta_values.get("description", [])
            if len(descriptions) == 1 and descriptions[0].strip():
                normalized_description = " ".join(descriptions[0].split()).casefold()
                article_description_to_pages.setdefault(normalized_description, []).append(rel)

        for raw_url in parser.links:
            target = local_target(raw_url)
            if target is not None and not target_exists(public_dir, target):
                errors.append(f"[link] 없는 경로 {raw_url!r}: {rel}")

            fragment_target = local_fragment_target(raw_url, html_file, public_dir)
            if fragment_target is not None:
                target_html, fragment = fragment_target
                target_parser = parsed_pages.get(target_html)
                if target_parser is None:
                    target_parser = PageParser()
                    try:
                        target_parser.feed(target_html.read_text(encoding="utf-8"))
                    except (OSError, UnicodeError) as exc:
                        errors.append(f"[html] 앵커 대상 읽기 실패: {rel} -> {raw_url!r} ({exc})")
                        continue
                    parsed_pages[target_html] = target_parser
                if fragment not in target_parser.ids:
                    errors.append(f"[anchor] 없는 앵커 {raw_url!r}: {rel}")

        for raw_url in parser.unsafe_blank_links:
            errors.append(
                f"[security] 새 창 링크에 rel=\"noopener noreferrer\" 누락: {rel} -> {raw_url}"
            )

        duplicate_ids = sorted({element_id for element_id in parser.ids if parser.ids.count(element_id) > 1})
        for element_id in duplicate_ids:
            errors.append(f"[accessibility] 중복 id {element_id!r}: {rel}")

        for image_src in parser.images_without_alt:
            errors.append(f"[accessibility] 이미지 alt 속성 누락: {rel} -> {image_src}")

    for canonical, pages in canonical_to_pages.items():
        if len(pages) > 1:
            sample = ", ".join(str(page) for page in pages[:3])
            warnings.append(f"[canonical] 중복 {canonical}: {sample}")

    for description, pages in article_description_to_pages.items():
        if len(pages) > 1:
            sample = ", ".join(str(page) for page in pages[:3])
            warnings.append(
                f"[seo] article description 중복 ({len(description)}자): {sample}"
            )

    return sorted(set(errors)), sorted(set(warnings))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("public_dir", nargs="?", type=Path, default=DEFAULT_PUBLIC_DIR)
    parser.add_argument(
        "--public-dir", dest="public_dir", type=Path, default=argparse.SUPPRESS,
        help="검사할 Hugo 생성 디렉터리 (위치 인자와 동일)",
    )
    args = parser.parse_args()
    errors, warnings = validate(args.public_dir.resolve())

    for warning in warnings:
        print(f"WARN  {warning}")
    for error in errors:
        print(f"ERROR {error}")
    print("\n요약")
    print(f"- HTML    : {len(list(args.public_dir.resolve().rglob('*.html')))}")
    print(f"- warnings: {len(warnings)}")
    print(f"- errors  : {len(errors)}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
