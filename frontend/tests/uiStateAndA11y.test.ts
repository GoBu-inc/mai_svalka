import "./happyDomPreload";
import {
  clickEl,
  flushAct,
  installDomEnv,
  jsonResponse,
  runInAct,
  sseResponse,
  teardownDomEnv,
  typeInput,
  waitForCondition,
  type DomEnv,
} from "./domTestUtils";
import { after, afterEach, describe, it } from "node:test";
import assert from "node:assert/strict";
import { createElement, useEffect, useState } from "react";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useNavigationType,
} from "react-router-dom";
import App from "../src/App";
import AiMissionFilters, { EMPTY_CONTEXT } from "../src/components/AiMissionFilters";
import AiSearchWidget from "../src/components/AiSearchWidget";
import ErrorBoundary from "../src/components/ErrorBoundary";
import FavoriteStar from "../src/components/FavoriteStar";
import SearchableSelect from "../src/components/SearchableSelect";
import ToastProvider from "../src/components/ToastProvider";
import MarkdownDocView from "../src/components/preview/MarkdownDocView";
import { TooltipProvider } from "../src/components/ui/tooltip";
import TeacherMaterialsSection from "../src/components/teachers/TeacherMaterialsSection";
import GroupsLevel from "../src/components/tree/GroupsLevel";
import ProfileProvider from "../src/context/ProfileContext";
import AiAssistantPage from "../src/pages/AiAssistantPage";
import LibraryPage from "../src/pages/LibraryPage";
import ProfilePage from "../src/pages/ProfilePage";

let env: DomEnv | null = null;

afterEach(async () => {
  if (env) {
    await env.cleanup();
    env = null;
  }
});

after(async () => {
  await teardownDomEnv();
});

function withProfileProviders(node: ReturnType<typeof createElement>, initialEntries = ["/"]) {
  return createElement(
    MemoryRouter,
    { initialEntries },
    createElement(
      ToastProvider,
      null,
      createElement(ProfileProvider, null, node),
    ),
  );
}

describe("uiStateAndA11y", () => {
  it("FavoriteStar сериализует клики и блокирует спам до завершения запроса", async () => {
    env = installDomEnv();
    let postCalls = 0;
    let inFlight = 0;
    let maxInFlight = 0;
    let profileLoaded = false;
    let resolvePost: (() => void) | null = null;

    globalThis.fetch = async (input, init) => {
      const url = String(input);
      if (url.endsWith("/me/profile")) {
        profileLoaded = true;
        return jsonResponse({ institute: null, group: null, course: null, favorites: [] });
      }
      if (url.endsWith("/me/favorites") && init?.method === "POST") {
        postCalls += 1;
        inFlight += 1;
        maxInFlight = Math.max(maxInFlight, inFlight);
        await new Promise<void>((resolve) => {
          resolvePost = resolve;
        });
        inFlight -= 1;
        return jsonResponse({ ok: true, created: true });
      }
      return jsonResponse({});
    };

    await env.mount(
      withProfileProviders(
        createElement(FavoriteStar, { entityType: "material", entityId: 42, label: "Лаба" }),
      ),
    );
    await waitForCondition(() => profileLoaded);
    await flushAct(20);

    const btn = env.container.querySelector("button") as HTMLButtonElement;
    assert.ok(btn);
    assert.equal(btn.disabled, false);

    // Первый клик блокирует кнопку и запускает ровно 1 запрос.
    await clickEl(btn);
    await waitForCondition(() => postCalls === 1);
    assert.equal(btn.disabled, true);
    assert.equal(btn.getAttribute("aria-busy"), "true");
    assert.equal(btn.getAttribute("aria-pressed"), "true");

    // Быстрый спам кликами по кнопке во время ожидания не порождает новых запросов.
    await runInAct(() => {
      btn.click();
      btn.click();
      btn.click();
    });
    await flushAct(20);
    assert.equal(postCalls, 1);
    assert.equal(maxInFlight, 1);

    resolvePost?.();
    await waitForCondition(() => !btn.disabled);
    assert.equal(btn.getAttribute("aria-busy"), "false");
    assert.equal(postCalls, 1);
  });

  it("LibraryPage: каскад institute_id -> сброс subject_id, фильтр Курс и PUSH при пагинации", async () => {
    env = installDomEnv();
    const materialRequests: string[] = [];
    let institutesLoaded = false;
    let latestLocation = "";
    let latestNavType = "";

    function NavSpy() {
      const loc = useLocation();
      const navType = useNavigationType();
      useEffect(() => {
        latestLocation = `${loc.pathname}${loc.search}`;
        latestNavType = navType;
      }, [loc, navType]);
      return null;
    }

    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.endsWith("/me/profile")) {
        return jsonResponse({ institute: null, group: null, course: null, favorites: [] });
      }
      if (url.includes("/tree/institutes")) {
        institutesLoaded = true;
        return jsonResponse([
          { id: 1, number: 1, name: "Институт 1", short_name: "И1", departments_count: 1, subjects_count: 1, teachers_count: 1, materials_count: 10 },
          { id: 2, number: 2, name: "Институт 2", short_name: "И2", departments_count: 1, subjects_count: 1, teachers_count: 1, materials_count: 15 },
        ]);
      }
      if (url.includes("/directory/subjects")) {
        return new Response(
          JSON.stringify([{ id: 10, canonical_name: "Матан", aliases: [], department_id: null }]),
          { status: 200, headers: { "Content-Type": "application/json", "X-Total-Count": "1" } },
        );
      }
      if (url.includes("/materials")) {
        materialRequests.push(url);
        return jsonResponse({
          items: [
            {
              id: 101,
              title: "Конспект",
              teacher: "",
              discipline: "Матан",
              type: "lecture",
              tags: [],
              score: 5,
              created_at: "2026-01-01T00:00:00Z",
              institute: "И2",
              course: 3,
              downloads: 10,
              status: "ready",
            },
          ],
          total: 25,
          page: 1,
          page_size: 12,
        });
      }
      return jsonResponse({});
    };

    await env.mount(
      withProfileProviders(
        createElement(
          Routes,
          null,
          createElement(Route, {
            path: "/library",
            element: createElement("div", null, createElement(NavSpy), createElement(LibraryPage)),
          }),
        ),
        ["/library?institute_id=1&subject_id=10"],
      ),
    );
    await waitForCondition(() => institutesLoaded && materialRequests.length >= 1);
    await flushAct(20);

    const pickSelectOption = async (ariaLabel: string, optionNeedle: string) => {
      const trigger = env!.dom.document.querySelector(
        `button[role="combobox"][aria-label="${ariaLabel}"]`,
      ) as HTMLElement;
      assert.ok(trigger, `missing trigger ${ariaLabel}`);
      await runInAct(() => {
        trigger.dispatchEvent(new env!.dom.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
      await waitForCondition(() => env!.dom.document.querySelectorAll('[role="option"]').length > 0);
      const options = Array.from(env!.dom.document.querySelectorAll('[role="option"]'));
      const target = options.find((el) => (el.textContent ?? "").includes(optionNeedle)) as HTMLElement;
      assert.ok(target, `missing option ${optionNeedle} in [${options.map((o) => o.textContent).join(", ")}]`);
      await clickEl(target);
      await flushAct(25);
    };

    await pickSelectOption("Фильтр по институту", "Институт 2");
    assert.equal(latestLocation.includes("institute_id=2"), true);
    assert.equal(latestLocation.includes("subject_id="), false);
    const leaked = materialRequests.some((u) => u.includes("institute_id=2") && u.includes("subject_id=10"));
    assert.equal(leaked, false);

    await pickSelectOption("Фильтр по курсу", "3 курс");
    assert.equal(latestLocation.includes("course=3"), true);

    const nextBtn = Array.from(env.container.querySelectorAll("button")).find((b) =>
      (b.textContent ?? "").includes("Вперёд"),
    ) as HTMLButtonElement;
    assert.ok(nextBtn);
    await clickEl(nextBtn);
    await flushAct(25);
    assert.equal(latestNavType, "PUSH");
    assert.equal(latestLocation.includes("page=2"), true);
  });

  it("ScrollToTop в App скроллит при переходе вперёд и не скроллит в (0, 0) при POP", async () => {
    env = installDomEnv("https://mai.test/");
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.endsWith("/me/profile")) {
        return jsonResponse({ institute: null, group: null, course: null, favorites: [] });
      }
      if (url.endsWith("/stats")) {
        return jsonResponse({ materials: 10, teachers: 5, teachers_with_profile: 3, institutes: 2, articles: 1 });
      }
      if (url.includes("/materials")) {
        return jsonResponse({ items: [], total: 0, page: 1, page_size: 12 });
      }
      if (url.includes("/tree")) {
        return jsonResponse([]);
      }
      if (url.includes("/directory/subjects")) {
        return new Response("[]", { status: 200, headers: { "Content-Type": "application/json", "X-Total-Count": "0" } });
      }
      return jsonResponse([]);
    };

    await env.mount(createElement(App));
    await waitForCondition(() => env!.container.querySelector('a[href="/library"]') !== null);
    await flushAct(25);

    env.scrollCalls.length = 0;
    const libLink = env.container.querySelector('a[href="/library"]') as HTMLAnchorElement;
    await clickEl(libLink);
    await waitForCondition(() => env!.dom.location.pathname === "/library");
    await flushAct(30);
    assert.ok(env.scrollCalls.some((c) => c.top === 0));

    env.scrollCalls.length = 0;
    await runInAct(() => {
      env!.dom.history.back();
      env!.dom.dispatchEvent(new env!.dom.PopStateEvent("popstate"));
    });
    await flushAct(30);
    assert.equal(env.scrollCalls.length, 0);
  });

  it("ErrorBoundary сбрасывается при смене resetKey", async () => {
    env = installDomEnv();
    function Bomb({ crash }: { crash: boolean }) {
      if (crash) throw new Error("Render boom");
      return createElement("p", { "data-testid": "ok" }, "Восстановлено");
    }

    const origConsoleError = console.error;
    console.error = () => undefined;
    try {
      await env.mount(
        createElement(ErrorBoundary, { resetKey: "route-a" }, createElement(Bomb, { crash: true })),
      );
      assert.equal((env.container.textContent ?? "").includes("Интерфейс остановлен"), true);

      await env.rerender(
        createElement(ErrorBoundary, { resetKey: "route-b" }, createElement(Bomb, { crash: false })),
      );
      assert.equal(env.container.querySelector('[data-testid="ok"]')?.textContent, "Восстановлено");
    } finally {
      console.error = origConsoleError;
    }
  });

  it("SearchableSelect и AiMissionFilters: без <button> внутри role=option и валидные aria-controls/aria-activedescendant", async () => {
    env = installDomEnv();
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.includes("/directory/teachers")) {
        return jsonResponse({
          items: [
            { id: 11, full_name: "Иванов И.И.", department_code: "806", institute_id: 8, institute_number: 8 },
          ],
          total: 1,
        });
      }
      return jsonResponse({ items: [], total: 0 });
    };

    await env.mount(
      createElement(
        "div",
        null,
        createElement(SearchableSelect, {
          options: [
            { value: "1", label: "Математический анализ" },
            { value: "2", label: "Линейная алгебра" },
          ],
          value: "",
          onChange: () => undefined,
          ariaLabel: "Выбор предмета",
        }),
        createElement(AiMissionFilters, {
          context: EMPTY_CONTEXT,
          institutes: [],
          subjects: [],
          subjectsTotal: 0,
          subjectsLoading: false,
          subjectLabel: "",
          teacherName: null,
          teacherQuery: "Иван",
          teacherLoading: false,
          onChangeContext: () => undefined,
          onSubjectSearch: () => undefined,
          onSubjectLabelChange: () => undefined,
          onTeacherQueryChange: () => undefined,
          onTeacherNameChange: () => undefined,
          onResetContextKey: () => undefined,
          onResetAll: () => undefined,
          onClearTeacherInput: () => undefined,
        }),
      ),
    );

    const subjCombo = env.container.querySelector('input[aria-label="Выбор предмета"]') as HTMLInputElement;
    await clickEl(subjCombo);
    await flushAct(20);
    const subjListboxId = subjCombo.getAttribute("aria-controls");
    const subjActiveId = subjCombo.getAttribute("aria-activedescendant");
    assert.ok(subjListboxId && env.dom.document.getElementById(subjListboxId)?.getAttribute("role") === "listbox");
    assert.ok(subjActiveId && env.dom.document.getElementById(subjActiveId)?.getAttribute("role") === "option");
    for (const opt of env.container.querySelectorAll('[role="option"]')) {
      assert.equal(opt.querySelectorAll("button").length, 0);
    }

    const teacherCombo = env.container.querySelector('input[aria-label="Поиск преподавателя по фамилии"]') as HTMLInputElement;
    await runInAct(() => {
      teacherCombo.focus();
      teacherCombo.dispatchEvent(new env!.dom.FocusEvent("focus", { bubbles: true }));
    });
    await waitForCondition(() => env!.container.querySelectorAll("#ai-teacher-listbox [role='option']").length > 0);
    assert.equal(teacherCombo.getAttribute("aria-controls"), "ai-teacher-listbox");
    const activeTeacherId = teacherCombo.getAttribute("aria-activedescendant");
    assert.ok(activeTeacherId && env.dom.document.getElementById(activeTeacherId)?.getAttribute("role") === "option");
    for (const opt of env.container.querySelectorAll('#ai-teacher-listbox [role="option"]')) {
      assert.equal(opt.querySelectorAll("button").length, 0);
    }
  });

  it("Tabs в ProfilePage, AiSearchWidget, TeacherMaterialsSection и GroupsLevel связывают каждый [role=tab] с [role=tabpanel]", async () => {
    env = installDomEnv();
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.endsWith("/me/profile")) {
        return jsonResponse({ institute: null, group: null, course: null, favorites: [] });
      }
      if (url.endsWith("/me/favorites")) {
        return jsonResponse({ groups: [], subjects: [], teachers: [], materials: [] });
      }
      return jsonResponse({});
    };

    const verifyAllTabsHavePanels = async () => {
      const tabs = Array.from(env!.container.querySelectorAll('[role="tab"]')) as HTMLElement[];
      assert.ok(tabs.length >= 2);
      for (const tab of tabs) {
        await runInAct(() => {
          tab.dispatchEvent(
            new env!.dom.PointerEvent("pointerdown", { bubbles: true, button: 0, pointerType: "mouse" }),
          );
          tab.dispatchEvent(new env!.dom.MouseEvent("mousedown", { bubbles: true, button: 0 }));
          tab.click();
        });
        await flushAct(15);
        const panelId = tab.getAttribute("aria-controls");
        assert.ok(panelId, `tab ${tab.textContent} missing aria-controls`);
        const panel = env!.dom.document.getElementById(panelId);
        assert.ok(panel, `missing tabpanel #${panelId}`);
        assert.equal(panel.getAttribute("role"), "tabpanel");
      }
    };

    await env.mount(withProfileProviders(createElement(ProfilePage)));
    await flushAct(30);
    await verifyAllTabsHavePanels();

    await env.rerender(withProfileProviders(createElement(AiSearchWidget)));
    await verifyAllTabsHavePanels();

    function TeacherTabsHarness() {
      const [activeType, setActiveType] = useState("all");
      return createElement(TeacherMaterialsSection, {
        card: {
          id: 1,
          full_name: "Петров П.П.",
          surname: "Петров",
          aliases: [],
          department_id: 1,
          department_code: "806",
          department_name: "Кафедра",
          institute_id: 8,
          institute_number: 8,
          academic_degree: null,
          official_url: null,
          teaching_style: null,
          strictness_score: null,
          requirements_summary: null,
          exam_tips: null,
          reviews_count: 0,
          reviews: [],
          tabs: [{ type: "lecture", label: "Лекции", count: 2 }],
          materials_total: 2,
          subject_id: null,
          profile_updated_at: null,
          subjects: [],
        },
        activeType,
        page: 1,
        totalPages: 1,
        materials: [],
        loading: false,
        error: null,
        onUpdateParams: (patch) => setActiveType(patch.type ?? "all"),
        onRetry: () => undefined,
      });
    }
    await env.rerender(withProfileProviders(createElement(TeacherTabsHarness)));
    await verifyAllTabsHavePanels();

    function GroupsTabsHarness() {
      const [course, setCourse] = useState<number>(1);
      return createElement(GroupsLevel, {
        institute: {
          id: 8,
          number: 8,
          name: "Институт №8",
          short_name: "И8",
          kind: "institute",
          is_active_schedule: true,
          groups_count: 2,
          courses: [1, 2],
          subjects_count: 1,
          teachers_count: 1,
          materials_count: 1,
        },
        groups: [],
        loading: false,
        activeCourse: course,
        profileGroupId: null,
        onSelectCourse: setCourse,
        onOpenGroup: () => undefined,
      });
    }
    await env.rerender(withProfileProviders(createElement(GroupsTabsHarness)));
    await verifyAllTabsHavePanels();
  });

  it("MarkdownDocView рендерит «Читать»/«Исходник» и нейтрализует XSS", async () => {
    env = installDomEnv();
    const md = [
      "# Заголовок",
      "",
      "| Поле | Значение |",
      "| --- | --- |",
      "| Безопасно | [MAI](https://mai.ru) |",
      "| Опасно | [XSS](javascript:alert(1)) |",
      "",
      "<script>window.__xss=1</script>",
    ].join("\n");

    await env.mount(
      createElement(
        TooltipProvider,
        null,
        createElement(MarkdownDocView, {
          data: {
            ok: true,
            kind: "code_text",
            encoding: "utf-8",
            lines: md.split("\n"),
            totalLines: md.split("\n").length,
            truncated: false,
            fullText: md,
          },
          formatLabel: "MD",
          downloadUrl: "/api/materials/files/1/download?download=true",
        }),
      ),
    );

    const readBtn = Array.from(env.container.querySelectorAll("button")).find((b) =>
      (b.textContent ?? "").includes("Читать"),
    ) as HTMLButtonElement;
    const srcBtn = Array.from(env.container.querySelectorAll("button")).find((b) =>
      (b.textContent ?? "").includes("Исходник"),
    ) as HTMLButtonElement;
    assert.equal(readBtn.getAttribute("aria-pressed"), "true");
    assert.equal(srcBtn.getAttribute("aria-pressed"), "false");
    assert.ok(env.container.querySelector("table"));
    assert.equal(env.container.querySelectorAll("script").length, 0);
    assert.equal(env.container.querySelectorAll('a[href^="javascript:"]').length, 0);
    assert.ok(env.container.querySelector('a[href="https://mai.ru"]'));

    await clickEl(srcBtn);
    await flushAct(15);
    assert.equal(srcBtn.getAttribute("aria-pressed"), "true");
    assert.equal(env.container.querySelector("thead"), null);
    assert.equal((env.container.textContent ?? "").includes("# Заголовок"), true);
  });

  it("AiAssistantPage: ошибка SSE до delta сохраняет вопрос с кнопкой Повторить; POP не перезапускает ?q=", async () => {
    env = installDomEnv();
    let streamCalls = 0;
    let streamBehavior: "error" | "ok" = "error";

    const mockAiFetch: typeof fetch = async (input) => {
      const url = String(input);
      if (url.endsWith("/me/profile")) {
        return jsonResponse({ institute: null, group: null, course: null, favorites: [] });
      }
      if (url.includes("/directory/institutes")) {
        return jsonResponse([]);
      }
      if (url.includes("/directory/subjects")) {
        return new Response("[]", { status: 200, headers: { "Content-Type": "application/json", "X-Total-Count": "0" } });
      }
      if (url.includes("/search/ai/stream")) {
        streamCalls += 1;
        if (streamBehavior === "error") {
          return sseResponse(['event: error\ndata: {"message":"Временный сбой"}\n\n']);
        }
        return sseResponse([
          'event: meta\ndata: {"sources":[],"source_items":[],"teachers":[],"knowledge_articles":[],"applied_context":{},"requested_context":{},"context_fallback":"none","cached":false}\n\n',
          'event: delta\ndata: {"text":"Ответ"}\n\n',
          'event: done\ndata: {"answer":"Ответ","llm_provider":"deepseek","citations_valid":[],"citations_stripped":[]}\n\n',
        ]);
      }
      return jsonResponse({});
    };
    globalThis.fetch = mockAiFetch;

    await env.mount(
      withProfileProviders(
        createElement(
          Routes,
          null,
          createElement(Route, { path: "/ai", element: createElement(AiAssistantPage) }),
        ),
        ["/ai"],
      ),
    );
    await flushAct(30);

    const input = env.container.querySelector('input[aria-label="Вопрос к ИИ"]') as HTMLInputElement;
    const submitBtn = env.container.querySelector('button[type="submit"]') as HTMLButtonElement;
    await typeInput(input, "Что такое 3НФ?");
    await clickEl(submitBtn);
    await waitForCondition(() => streamCalls === 1);
    await flushAct(30);

    assert.equal(input.value, "Что такое 3НФ?");
    const retryBtn = Array.from(env.container.querySelectorAll("button")).find((b) =>
      (b.textContent ?? "").includes("Повторить"),
    );
    assert.ok(retryBtn, "должна отобразиться кнопка Повторить");

    streamBehavior = "ok";
    streamCalls = 0;
    await env.cleanup();
    env = installDomEnv();
    globalThis.fetch = mockAiFetch;

    let navFn!: ReturnType<typeof useNavigate>;
    function NavHelper() {
      navFn = useNavigate();
      return null;
    }

    await env.mount(
      withProfileProviders(
        createElement(
          Routes,
          null,
          createElement(Route, {
            path: "/ai",
            element: createElement("div", null, createElement(NavHelper), createElement(AiAssistantPage)),
          }),
          createElement(Route, {
            path: "/other",
            element: createElement("div", null, createElement(NavHelper), "Other"),
          }),
        ),
        ["/ai?q=%D0%9C%D0%B0%D1%82%D0%B0%D0%BD"],
      ),
    );
    await waitForCondition(() => streamCalls === 1);
    await flushAct(30);

    await runInAct(() => navFn("/other"));
    await flushAct(20);
    await runInAct(() => navFn(-1));
    await flushAct(40);
    assert.equal(streamCalls, 1, "POP назад не должен перезапускать ?q=");
  });
});
