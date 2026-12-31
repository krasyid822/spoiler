import json
import os
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[2]
README_PATH = ROOT / "README.md"
POSTS_PATH = ROOT / "_posts"
MINIMUM_ARTICLE_WORDS = 250
MAXIMUM_ARTICLE_WORDS = 10000
REQUIRED_FIELDS = {"title", "description", "categories", "tags", "content", "sources"}
RESULT_REQUIRED_FIELDS = {"posts", "duplicate_decisions"}
POST_REQUIRED_FIELDS = REQUIRED_FIELDS | {"source_items"}
CATEGORY_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SECTION_PATTERN = re.compile(r"(?ms)^### Hasil AI \(JSON\)\s*\n(.*?)(?=^### |\Z)")
LIST_ITEM_PATTERN = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*?)\s*$")
START_MARKER = "===START==="
END_MARKER = "===END==="


class ValidationError(ValueError):
    pass


def word_count(text):
    return len(re.findall(r"\b[\w'-]+\b", text, flags=re.UNICODE))


def readme_items(readme):
    return [item for item, _, _ in readme_item_records(readme)]


def readme_line_value(line):
    match = LIST_ITEM_PATTERN.match(line.rstrip("\r\n"))
    return match.group(1).strip() if match else line.strip()


def readme_item_records(readme):
    lines = readme.splitlines(keepends=True)
    records = []
    index = 0

    while index < len(lines):
        line = lines[index].rstrip("\r\n")
        match = LIST_ITEM_PATTERN.match(line)
        item = readme_line_value(line)

        if item == END_MARKER:
            raise ValidationError(f"Found {END_MARKER} without a matching {START_MARKER}.")
        if item == START_MARKER:
            end_index = next(
                (
                    candidate
                    for candidate in range(index + 1, len(lines))
                    if readme_line_value(lines[candidate]) == END_MARKER
                ),
                None,
            )
            if end_index is None:
                raise ValidationError(f"Found {START_MARKER} without a matching {END_MARKER}.")
            block = "".join(lines[index + 1 : end_index]).strip()
            if not block:
                raise ValidationError(f"The topic between {START_MARKER} and {END_MARKER} is empty.")
            records.append((block, index, end_index + 1))
            index = end_index + 1
            continue
        if not match or not item:
            index += 1
            continue

        records.append((item, index, index + 1))
        index += 1

    return records


def correct_legacy_grouped_source_items(selected_items, readme):
    pending = set(readme_items(readme))
    selected = set(selected_items)
    candidates = []
    lines = readme.splitlines(keepends=True)

    for item, start, end in readme_item_records(readme):
        if end - start == 1:
            continue
        internal_items = {
            match.group(1).strip()
            for line in lines[start + 1 : end - 1]
            if (match := LIST_ITEM_PATTERN.match(line.rstrip("\r\n")))
        }
        if (
            internal_items
            and not internal_items.intersection(pending)
            and internal_items.issubset(selected)
        ):
            candidates.append((item, internal_items))

    occurrences = Counter(
        internal_item
        for _, internal_items in candidates
        for internal_item in internal_items
    )
    mappings = {
        internal_item: item
        for item, internal_items in candidates
        for internal_item in internal_items
        if occurrences[internal_item] == 1
    }
    if not mappings:
        return selected_items, False

    corrected = []
    added_topics = set()
    for item in selected_items:
        topic = mappings.get(item)
        if topic:
            if topic not in added_topics:
                corrected.append(topic)
                added_topics.add(topic)
        elif item not in pending and item in {"=START=", "=END="}:
            continue
        else:
            corrected.append(item)
    return corrected, True


def correct_split_source_items(selected_items, pending_items):
    pending = set(pending_items)
    corrected = []
    changed = False
    index = 0

    while index < len(selected_items):
        item = selected_items[index]
        if item in pending:
            corrected.append(item)
            index += 1
            continue

        matches = []
        for end in range(index + 2, len(selected_items) + 1):
            parts = selected_items[index:end]
            if any(part in pending for part in parts):
                continue
            joined = '", "'.join(parts)
            variants = {
                joined,
                joined.replace('\'"', '"'),
                joined.replace("'", '"'),
                joined.replace("'", ""),
            }
            matches.extend(
                (end, candidate)
                for candidate in variants
                if candidate in pending
            )
        matches = list(dict.fromkeys(matches))
        if len(matches) != 1:
            corrected.append(item)
            index += 1
            continue

        end, source_item = matches[0]
        corrected.append(source_item)
        changed = True
        index = end

    return corrected, changed


def published_source_items(posts_path=POSTS_PATH):
    items = set()
    if not posts_path.exists():
        return items
    for post_path in posts_path.glob("*.md"):
        text = post_path.read_text(encoding="utf-8")
        front_matter = re.match(r"\A---\n(.*?)\n---(?:\n|\Z)", text, flags=re.DOTALL)
        if front_matter:
            source_block = re.search(
                r"(?ms)^source_items:\s*\n((?:[ \t]+-[^\n]*\n?)*)",
                front_matter.group(1),
            )
            if source_block:
                for line in source_block.group(1).splitlines():
                    value = re.fullmatch(r'\s+-\s+("(?:[^"\\]|\\.)*")', line)
                    if value:
                        items.add(json.loads(value.group(1)))
    return items


def find_duplicate_items(readme, posts_path=POSTS_PATH):
    items = readme_items(readme)
    counts = Counter(items)
    previously_published = published_source_items(posts_path)
    post_texts = (
        [post.read_text(encoding="utf-8") for post in posts_path.glob("*.md")]
        if posts_path.exists()
        else []
    )
    already_processed = {
        item
        for item in dict.fromkeys(items)
        if item in previously_published
        or any(
            item == line.strip()
            for text in post_texts
            for line in text.splitlines()
        )
    }
    return [
        {
            "item": item,
            "occurrences": counts[item],
            "previously_processed": item in already_processed,
        }
        for item in dict.fromkeys(items)
        if counts[item] > 1 or item in already_processed
    ]


def escape_unescaped_quotes(text, forced_escape_positions=frozenset()):
    repaired = []
    in_string = False
    changed = False
    terminator_positions = []
    index = 0

    while index < len(text):
        char = text[index]
        if not in_string:
            repaired.append(char)
            if char == '"':
                in_string = True
            index += 1
            continue

        if char == "\\":
            repaired.append(text[index : index + 2])
            index += 2
            continue

        if char == '"':
            if index in forced_escape_positions:
                repaired.append(r"\"")
                changed = True
                index += 1
                continue
            lookahead = index + 1
            while lookahead < len(text) and text[lookahead].isspace():
                lookahead += 1
            if lookahead == len(text) or text[lookahead] in ",}]:":  # probable string terminator
                in_string = False
                repaired.append(char)
                terminator_positions.append(index)
            else:
                repaired.append(r"\"")
                changed = True
            index += 1
            continue

        repaired.append(char)
        index += 1

    return "".join(repaired), changed, terminator_positions


def has_result_shape(payload):
    return (
        isinstance(payload, dict)
        and set(payload) == RESULT_REQUIRED_FIELDS
        and isinstance(payload["posts"], list)
        and bool(payload["posts"])
        and all(
            isinstance(post, dict) and set(post) == POST_REQUIRED_FIELDS
            for post in payload["posts"]
        )
        and isinstance(payload["duplicate_decisions"], list)
    )


def parse_json_with_quote_repair(text, original_error_position):
    pending = deque([frozenset()])
    visited = set()
    attempts = 0
    maximum_attempts = 256
    last_error = None
    last_validation_error = None
    invalid_shape = False

    while pending and attempts < maximum_attempts:
        forced_escape_positions = pending.popleft()
        if forced_escape_positions in visited:
            continue
        visited.add(forced_escape_positions)
        repaired, changed, terminator_positions = escape_unescaped_quotes(
            text,
            forced_escape_positions,
        )
        attempts += 1
        if not changed:
            continue
        try:
            payload = json.loads(repaired, object_pairs_hook=reject_duplicate_keys)
            if not has_result_shape(payload):
                invalid_shape = True
                repairable_positions = sorted(
                    [
                        position
                        for position in terminator_positions
                        if abs(position - original_error_position) <= 512
                        and position not in forced_escape_positions
                    ],
                    key=lambda position: abs(position - original_error_position),
                )
                for position in repairable_positions:
                    pending.append(forced_escape_positions | {position})
                continue
            return payload
        except json.JSONDecodeError as error:
            last_error = error
            repairable_positions = sorted(
                [
                    position
                    for position in terminator_positions
                    if abs(position - error.pos) <= 512
                    and position not in forced_escape_positions
                ],
                key=lambda position: abs(position - error.pos),
            )
            for position in repairable_positions:
                pending.append(forced_escape_positions | {position})
        except ValidationError as error:
            last_validation_error = error
            repairable_positions = sorted(
                [
                    position
                    for position in terminator_positions
                    if abs(position - original_error_position) <= 512
                    and position not in forced_escape_positions
                ],
                key=lambda position: abs(position - original_error_position),
            )
            for position in repairable_positions:
                pending.append(forced_escape_positions | {position})

    if attempts >= maximum_attempts:
        raise ValidationError(
            "Automatic quote correction exceeded its safe retry limit."
        )
    if invalid_shape:
        raise ValidationError(
            "Automatic quote correction did not produce the required JSON fields."
        )
    if last_validation_error:
        raise last_validation_error
    if last_error:
        raise last_error
    raise ValidationError("No safe automatic quote correction was found.")


def issue_result(issue_body):
    match = SECTION_PATTERN.search(issue_body)
    result = match.group(1).strip() if match else issue_body.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n?(.*?)\n?```", result, flags=re.DOTALL)
    if fenced:
        result = fenced.group(1).strip()
    try:
        return json.loads(result, object_pairs_hook=reject_duplicate_keys)
    except json.JSONDecodeError as error:
        try:
            payload = parse_json_with_quote_repair(result, error.pos)
        except (json.JSONDecodeError, ValidationError) as repair_error:
            raise ValidationError(
                "Result must be valid JSON with no duplicate keys; "
                f"automatic quote correction failed: {repair_error}"
            ) from error
        print("Automatically corrected unescaped double quotes in JSON strings.")
        return payload
    except ValidationError as error:
        raise ValidationError(f"Result must be valid JSON with no duplicate keys: {error}") from error


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def require_text(payload, key, minimum, maximum):
    value = payload.get(key)
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise ValidationError(f"'{key}' must be text with {minimum}-{maximum} characters.")
    if value != value.strip():
        raise ValidationError(f"'{key}' must not have leading or trailing whitespace.")
    return value


def validate_categories(values, field, required):
    if not isinstance(values, list):
        raise ValidationError(f"'{field}' must be a JSON array.")
    if required and not 1 <= len(values) <= 3:
        raise ValidationError("'categories' must contain 1-3 items.")
    if not required and len(values) > 10:
        raise ValidationError("'tags' must contain no more than 10 items.")
    if any(
        not isinstance(value, str)
        or not CATEGORY_PATTERN.fullmatch(value)
        or len(value) > 40
        for value in values
    ):
        raise ValidationError(f"Every '{field}' item must use lowercase letters, digits, or hyphens.")
    if len(set(values)) != len(values):
        raise ValidationError(f"'{field}' must not contain duplicates.")
    return values


def validate_sources(sources):
    if not isinstance(sources, list) or len(sources) > 20:
        raise ValidationError("'sources' must be an array with no more than 20 items.")

    normalized = []
    for source in sources:
        if not isinstance(source, dict) or set(source) != {"title", "url"}:
            raise ValidationError("Each source must contain exactly 'title' and 'url'.")
        title = source["title"]
        url = source["url"]
        if (
            not isinstance(title, str)
            or not 1 <= len(title.strip()) <= 200
            or any(unicodedata.category(char).startswith("C") for char in title)
        ):
            raise ValidationError("Each source title must contain 1-200 characters.")
        if not isinstance(url, str) or len(url) > 2048 or any(char.isspace() for char in url):
            raise ValidationError("Each source URL must be a valid HTTPS URL.")
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or any(char in url for char in "<>")
        ):
            raise ValidationError("Each source URL must be a valid HTTPS URL.")
        normalized.append((title.strip(), url))
    return normalized


def validate_post(payload, readme, pending_items):
    if not isinstance(payload, dict) or set(payload) != POST_REQUIRED_FIELDS:
        raise ValidationError(
            f"Each post must contain exactly these fields: {', '.join(sorted(POST_REQUIRED_FIELDS))}."
        )

    title = require_text(payload, "title", 5, 120)
    description = require_text(payload, "description", 20, 200)
    categories = validate_categories(payload["categories"], "categories", required=True)
    tags = validate_categories(payload["tags"], "tags", required=False)
    content = payload["content"]
    if not isinstance(content, str) or not content.strip():
        raise ValidationError("'content' must be a non-empty Markdown string.")
    content = content.strip()

    article_words = word_count(content)
    if not MINIMUM_ARTICLE_WORDS <= article_words <= MAXIMUM_ARTICLE_WORDS:
        raise ValidationError(
            f"Each post must contain {MINIMUM_ARTICLE_WORDS}-{MAXIMUM_ARTICLE_WORDS} words "
            f"(received {article_words})."
        )
    if len(re.findall(r"(?m)^##\s+\S", content)) < 2:
        raise ValidationError("Every post must have at least two level-two Markdown headings.")

    selected_items = payload["source_items"]
    if not isinstance(selected_items, list) or not selected_items:
        raise ValidationError("Each post's 'source_items' must contain one README topic.")
    if any(not isinstance(item, str) for item in selected_items):
        raise ValidationError("Every 'source_items' value must exactly match a current README topic.")
    selected_items, split_items_corrected = correct_split_source_items(
        selected_items,
        pending_items,
    )
    if split_items_corrected:
        print("Automatically rejoined source_items split by unescaped quotes.")
    selected_items, source_items_corrected = correct_legacy_grouped_source_items(
        selected_items,
        readme,
    )
    if source_items_corrected:
        print("Automatically grouped legacy source_items between START/END markers.")
    if len(selected_items) != 1 or selected_items[0] not in pending_items:
        raise ValidationError(
            "Each post must identify exactly one complete README topic in 'source_items'."
        )

    sources = validate_sources(payload["sources"])
    if sources and any(
        not re.search(rf"(?<!\w)\[{index}\](?!\w)", content)
        for index in range(1, len(sources) + 1)
    ):
        raise ValidationError("Cite every source in that post as [1], [2], etc. in source order.")
    return {
        "title": title,
        "description": description,
        "categories": categories,
        "tags": tags,
        "content": content,
        "sources": sources,
        "source_items": selected_items,
    }


def validate_payload(payload, readme, posts_path=POSTS_PATH):
    if not isinstance(payload, dict) or set(payload) != RESULT_REQUIRED_FIELDS:
        raise ValidationError(
            f"Result must contain exactly these fields: {', '.join(sorted(RESULT_REQUIRED_FIELDS))}."
        )
    if not isinstance(payload["posts"], list) or not payload["posts"]:
        raise ValidationError("'posts' must contain at least one separate topic post.")

    pending_items = readme_items(readme)
    if not pending_items:
        raise ValidationError("README.md contains no pending topics.")
    articles = [
        validate_post(post, readme, pending_items)
        for post in payload["posts"]
    ]
    posted_items = [
        item
        for article in articles
        for item in article["source_items"]
    ]
    if len(set(posted_items)) != len(posted_items):
        raise ValidationError("A README topic must not appear in more than one post.")

    duplicates = find_duplicate_items(readme, posts_path)
    decisions = payload["duplicate_decisions"]
    if not isinstance(decisions, list):
        raise ValidationError("'duplicate_decisions' must be a JSON array.")
    duplicate_items = {duplicate["item"] for duplicate in duplicates}
    decisions_by_item = {}
    for decision in decisions:
        if (
            not isinstance(decision, dict)
            or set(decision) != {"item", "resolution"}
            or not isinstance(decision["item"], str)
            or not isinstance(decision["resolution"], str)
            or decision["item"] not in duplicate_items
            or decision["resolution"] not in {"process", "skip"}
            or decision["item"] in decisions_by_item
        ):
            raise ValidationError("Each duplicate decision must identify one duplicate and choose 'process' or 'skip'.")
        decisions_by_item[decision["item"]] = decision["resolution"]
    if set(decisions_by_item) != duplicate_items:
        raise ValidationError("Resolve every exact duplicate through an AI question-and-answer session first.")

    posted_set = set(posted_items)
    skipped_items = {
        item
        for item, resolution in decisions_by_item.items()
        if resolution == "skip"
    }
    if any(
        (resolution == "process") != (item in posted_set)
        for item, resolution in decisions_by_item.items()
    ):
        raise ValidationError("Processed duplicate topics must have one post; skipped topics must not.")
    if posted_set != set(pending_items) - skipped_items:
        raise ValidationError(
            "Every pending topic must have exactly one post unless its duplicate decision is 'skip'."
        )
    if any(
        item in article["content"]
        for item in skipped_items
        for article in articles
    ):
        raise ValidationError("Skipped duplicate topics must not appear in any generated post.")

    return {
        "posts": articles,
        "source_items": posted_items,
        "duplicate_decisions": decisions,
    }


def yaml_string(value):
    return json.dumps(value, ensure_ascii=False)


def render_post(article, date):
    front_matter = [
        "---",
        f"title: {yaml_string(article['title'])}",
        f"description: {yaml_string(article['description'])}",
        f"date: {date}",
        "categories:",
        *[f"  - {yaml_string(category)}" for category in article["categories"]],
        "tags:",
        *[f"  - {yaml_string(tag)}" for tag in article["tags"]],
        "source_items:",
        *[f"  - {yaml_string(item)}" for item in article["source_items"]],
        "---",
        "",
        article["content"],
    ]
    if article["sources"]:
        front_matter.extend(["", "## Sumber", ""])
        for index, (title, url) in enumerate(article["sources"], start=1):
            escaped_title = title.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
            front_matter.append(f"- [{index}] [{escaped_title}](<{url}>)")
    return "\n".join(front_matter) + "\n"


def slugify(title):
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")
    if not slug:
        raise ValidationError("Title must contain characters that can form a filename.")
    return slug[:80].rstrip("-")


def remove_processed_items(readme, processed_items):
    processed = set(processed_items)
    removed = set()
    lines = readme.splitlines(keepends=True)
    remove_lines = [False] * len(lines)
    for item, start, end in readme_item_records(readme):
        if item in processed:
            removed.add(item)
            for index in range(start, end):
                remove_lines[index] = True
    if removed != processed:
        raise ValidationError("Could not safely match every processed item in README.md.")
    return "".join(line for index, line in enumerate(lines) if not remove_lines[index])


def main():
    readme = README_PATH.read_text(encoding="utf-8")
    result = validate_payload(issue_result(os.environ["ISSUE_BODY"]), readme, POSTS_PATH)
    today = datetime.now(timezone.utc).date().isoformat()
    post_paths = [
        POSTS_PATH / f"{today}-{slugify(article['title'])}.md"
        for article in result["posts"]
    ]
    if len(set(post_paths)) != len(post_paths):
        raise ValidationError("Two generated posts resolve to the same filename.")
    for post_path in post_paths:
        if post_path.exists():
            raise ValidationError(f"A post already exists at {post_path.relative_to(ROOT)}.")
    for article, post_path in zip(result["posts"], post_paths):
        post_path.write_text(render_post(article, today), encoding="utf-8")
    README_PATH.write_text(
        remove_processed_items(readme, result["source_items"]),
        encoding="utf-8",
    )

    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write("post_paths<<EOF\n")
            output.write("\n".join(str(path.relative_to(ROOT)) for path in post_paths))
            output.write("\nEOF\n")
            output.write(f"post_count={len(post_paths)}\n")
    print(f"Validated and generated {len(post_paths)} separate posts.")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValidationError) as error:
        raise SystemExit(str(error)) from error
