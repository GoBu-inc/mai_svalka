# Покрытие файлов `frontend/**` аудитом (02_frontend_ux)

Источник списка: `git ls-files frontend/` (исключая `frontend/tests/**` и `frontend/tmp/**` на этапе чтения боевого кода).
Правило: `[ ]` -> `[x]` ставится строго после построчного чтения файла от 1-й до последней строки.

## Поток 1: API, либы, контекст, корень и конфиги (34/34)

- [x] `frontend/.dockerignore`
- [x] `frontend/Dockerfile.prod`
- [x] `frontend/index.html`
- [x] `frontend/package.json`
- [x] `frontend/package-lock.json` (lockfile: аудит зависимостей, источников и скриптов по всем 250 пакетам)
- [x] `frontend/postcss.config.js`
- [x] `frontend/tsconfig.json`
- [x] `frontend/tsconfig.node.json`
- [x] `frontend/vite.config.ts`
- [x] `frontend/public/favicon.svg`
- [x] `frontend/src/vite-env.d.ts`
- [x] `frontend/src/api.ts`
- [x] `frontend/src/api/admin.ts`
- [x] `frontend/src/api/ai_stream.ts`
- [x] `frontend/src/api/client.ts`
- [x] `frontend/src/api/forum.ts`
- [x] `frontend/src/api/index.ts`
- [x] `frontend/src/api/materials.ts`
- [x] `frontend/src/api/profile.ts`
- [x] `frontend/src/api/teachers.ts`
- [x] `frontend/src/api/tree.ts`
- [x] `frontend/src/api/types.ts`
- [x] `frontend/src/api/types_admin.ts`
- [x] `frontend/src/api/types_knowledge.ts`
- [x] `frontend/src/context/ProfileContext.tsx`
- [x] `frontend/src/lib/env.ts`
- [x] `frontend/src/lib/filePreview.ts`
- [x] `frontend/src/lib/labels.ts`
- [x] `frontend/src/lib/officePreview.ts`
- [x] `frontend/src/lib/pow.ts`
- [x] `frontend/src/lib/previewDetect.ts`
- [x] `frontend/src/lib/telegramWebApp.ts`
- [x] `frontend/src/lib/usePageTitle.ts`
- [x] `frontend/src/lib/utils.ts`

## Поток 2: Точка входа, стили, страницы и компоненты (75/75)

- [x] `frontend/tailwind.config.js`
- [x] `frontend/src/index.css`
- [x] `frontend/src/main.tsx`
- [x] `frontend/src/App.tsx`
- [x] `frontend/src/pages/AdminPage.tsx`
- [x] `frontend/src/pages/AiAssistantPage.tsx`
- [x] `frontend/src/pages/CreateThreadPage.tsx`
- [x] `frontend/src/pages/ForumPage.tsx`
- [x] `frontend/src/pages/HomePage.tsx`
- [x] `frontend/src/pages/LibraryPage.tsx`
- [x] `frontend/src/pages/MaterialPage.tsx`
- [x] `frontend/src/pages/NotFoundPage.tsx`
- [x] `frontend/src/pages/ProfilePage.tsx`
- [x] `frontend/src/pages/TeacherDetailPage.tsx`
- [x] `frontend/src/pages/TeachersPage.tsx`
- [x] `frontend/src/pages/ThreadPage.tsx`
- [x] `frontend/src/pages/TreePage.tsx`
- [x] `frontend/src/pages/UploadPage.tsx`
- [x] `frontend/src/components/AiAnswer.tsx`
- [x] `frontend/src/components/AiChatTurn.tsx`
- [x] `frontend/src/components/AiMissionFilters.tsx`
- [x] `frontend/src/components/AiSearchWidget.tsx`
- [x] `frontend/src/components/AppHeader.tsx`
- [x] `frontend/src/components/BugReportModal.tsx`
- [x] `frontend/src/components/ErrorBoundary.tsx`
- [x] `frontend/src/components/FavoriteStar.tsx`
- [x] `frontend/src/components/HeaderSearch.tsx`
- [x] `frontend/src/components/LegalModal.tsx`
- [x] `frontend/src/components/MaterialCard.tsx`
- [x] `frontend/src/components/PdfViewerModal.tsx`
- [x] `frontend/src/components/ProfileChip.tsx`
- [x] `frontend/src/components/ProfileModal.tsx`
- [x] `frontend/src/components/ReportModal.tsx`
- [x] `frontend/src/components/SearchableSelect.tsx`
- [x] `frontend/src/components/ShareButton.tsx`
- [x] `frontend/src/components/Skeleton.tsx`
- [x] `frontend/src/components/TeacherCard.tsx`
- [x] `frontend/src/components/ToastProvider.tsx`
- [x] `frontend/src/components/UploadFilesDropzone.tsx`
- [x] `frontend/src/components/UploadTeacherField.tsx`
- [x] `frontend/src/components/admin/AdminLoginGate.tsx`
- [x] `frontend/src/components/admin/DeepSeekQuotaCards.tsx`
- [x] `frontend/src/components/admin/ModerationItemCard.tsx`
- [x] `frontend/src/components/admin/ModerationTab.tsx`
- [x] `frontend/src/components/admin/OutboxDlqTab.tsx`
- [x] `frontend/src/components/admin/ReportResolvePanel.tsx`
- [x] `frontend/src/components/admin/ReportsTab.tsx`
- [x] `frontend/src/components/admin/ScraperQuotasTab.tsx`
- [x] `frontend/src/components/admin/ScraperSourcesTable.tsx`
- [x] `frontend/src/components/admin/TakedownAddForm.tsx`
- [x] `frontend/src/components/admin/TakedownsTab.tsx`
- [x] `frontend/src/components/admin/adminFormat.ts`
- [x] `frontend/src/components/preview/CodeTextView.tsx`
- [x] `frontend/src/components/preview/DocumentPreviewLazy.tsx`
- [x] `frontend/src/components/preview/IpynbView.tsx`
- [x] `frontend/src/components/preview/MaterialFilesSection.tsx`
- [x] `frontend/src/components/preview/OfficeDocView.tsx`
- [x] `frontend/src/components/teachers/TeacherDossierSection.tsx`
- [x] `frontend/src/components/teachers/TeacherHero.tsx`
- [x] `frontend/src/components/teachers/TeacherMaterialsSection.tsx`
- [x] `frontend/src/components/teachers/TeacherReviewsSection.tsx`
- [x] `frontend/src/components/tree/GroupQuickSearch.tsx`
- [x] `frontend/src/components/tree/GroupsLevel.tsx`
- [x] `frontend/src/components/tree/InstitutesLevel.tsx`
- [x] `frontend/src/components/tree/LessonTypeBadges.tsx`
- [x] `frontend/src/components/tree/SubjectDetailLevel.tsx`
- [x] `frontend/src/components/tree/SubjectsLevel.tsx`
- [x] `frontend/src/components/tree/TreeBreadcrumbs.tsx`
- [x] `frontend/src/components/ui/badge.tsx`
- [x] `frontend/src/components/ui/button.tsx`
- [x] `frontend/src/components/ui/dialog.tsx`
- [x] `frontend/src/components/ui/select.tsx`
- [x] `frontend/src/components/ui/sheet.tsx`
- [x] `frontend/src/components/ui/tabs.tsx`
- [x] `frontend/src/components/ui/tooltip.tsx`

## Бинарные ассеты и шрифты (3/3 — проверены на загрузку в браузере)

- [x] `frontend/public/su57-hero-800.webp` (HTTP 200/304 на `1440×900` DPR 1, декодирован в браузере)
- [x] `frontend/public/su57-hero.webp` (HTTP 200/304 на `1440×900` DPR 2, декодирован в браузере)
- [x] Self-hosted `@fontsource/*` `.woff2` (`@fontsource/manrope` + `@fontsource/ibm-plex-mono` HTTP 200/304, 0 внешних CDN)

## Тесты (изучены постфактум — строго ПОСЛЕ 100% завершения чтения боевого кода и Потока 5)

- [x] `frontend/tests/ai_stream.test.ts`
- [x] `frontend/tests/filePreview.test.ts`
- [x] `frontend/tests/pow.test.ts`
- [x] `frontend/tests/run_pow_tests.mjs`
- [x] `frontend/tests/run_preview_tests.mjs`
- [x] `frontend/tests/run_sse_tests.mjs`
- [x] `frontend/tmp/ai_stream.test.mjs`
