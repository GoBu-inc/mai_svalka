"""Адаптер студенческих учебных архивов МАИ на GitHub — фасад (W5-02 / F.3)."""
from __future__ import annotations

from ..classify_index import (  # noqa: F401
    GroupIndex,
    SubjectIndex,
    TeacherIndex,
    detect_course,
    detect_institute_number,
    dominant_institute,
)
from ..pipeline.materials import ingest_file, wait_for_worker_slot  # noqa: F401
from ..extract.attachments import download_attachment  # noqa: F401
from ..ai.classifier import classify_material  # noqa: F401
from .. import repository  # noqa: F401
from .base import BaseSiteAdapter
from .github_api import (  # noqa: F401
    GithubApi,
    HarvestStats,
    _strip_auth_header,
    blob_html_url,
    load_cache,
    raw_url,
    save_cache,
    tree_html_url,
)
from .github_bundling import (  # noqa: F401
    build_zip_bundle,
    download_raw_bytes,
    inspect_archive,
    select_code_bundles,
)
from .github_consts import *  # noqa: F403
from .github_consts import (  # noqa: F401
    _A_NS,
    _ADD_YOUR_FILES_RE,
    _CYRILLIC_RE,
    _EDU_MARKER_RE,
    _FALSE_POSITIVE_RE,
    _GITLAB_TEMPLATE_RE,
    _GROUP_CODE_QUERIES,
    _GROUP_CODE_RE,
    _NON_EDU_REPO_RE,
    _PLAIN_TEXT_EXTS,
    _STRONG_MAI_RE,
    _STRONG_SLUG_RE,
    _TEACHER_LABEL_RE,
    _TECHNICAL_STEM_RE,
    _THEMATIC_QUERIES,
    _TITUL_STEM_RE,
    _WEAK_MAI_RE,
)
from .github_ingest import (  # noqa: F401
    _RunContext,
    _deterministic_classification,
    _mime_for,
    _process_code_bundle,
    _process_file,
    _process_image_group,
    _skip_files,
)
from .github_plan import (  # noqa: F401
    PlanEntry,
    _parse_iso,
    build_plan,
    collect_repo_rows,
    collect_repos,
    load_checkpoint,
    run_github_source,
    save_checkpoint,
)
from .github_readme import (  # noqa: F401
    build_readme_context_map,
    clean_latex_markup,
    context_for_file,
    extract_readme_links,
    is_index_only_readme,
    is_template_readme,
    looks_like_toc,
    meaningful_length,
    strip_readme_links,
)
from .github_scoring import (  # noqa: F401
    _is_readme_path,
    _printable_runs,
    _safe_call,
    _safe_index,
    build_markdown,
    decode_plain,
    has_cyrillic,
    infer_material_type,
    is_technical_stem,
    legacy_doc_text,
    looks_like_mai,
    mai_evidence,
    name_has_mai,
    notebook_text,
    pptx_text,
    read_source_text,
    repo_full_name,
    repo_score,
    resolve_binding,
    select_files,
    skip_path,
    teacher_from_text,
    title_from_path,
)


class GithubMaiAdapter(BaseSiteAdapter):
    """Заглушка интерфейса: обход идёт не по HTML, а через GitHub API."""

    name = "github_mai"

    def seed_urls(self) -> list[str]:
        return []
