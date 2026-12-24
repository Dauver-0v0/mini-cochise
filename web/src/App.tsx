import { lazy } from "react";
import { BrowserRouter, Navigate, Route, Routes, useParams } from "react-router-dom";
import { AppProvider } from "./state";
import { AppShell } from "./shell/AppShell";

/*
 * Route-level code splitting: the shell, shared UI and API client stay in the
 * entry chunk, while each page (and its page-only dependencies) loads on
 * demand. AppShell renders a Suspense fallback inside <main> so the sidebar
 * remains usable while a page chunk is fetched.
 */
const HomePage = lazy(() =>
  import("./pages/HomePage").then((module) => ({ default: module.HomePage })),
);
const ProjectWorkspace = lazy(() =>
  import("./pages/ProjectWorkspace").then((module) => ({
    default: module.ProjectWorkspace,
  })),
);
const SettingsPage = lazy(() =>
  import("./pages/SettingsPage").then((module) => ({ default: module.SettingsPage })),
);
const ReportPage = lazy(() =>
  import("./pages/ReportPage").then((module) => ({ default: module.ReportPage })),
);
const ToolsPage = lazy(() =>
  import("./pages/ToolsPage").then((module) => ({ default: module.ToolsPage })),
);
const AssetsPage = lazy(() =>
  import("./pages/AssetsPage").then((module) => ({ default: module.AssetsPage })),
);
const HistoryPage = lazy(() =>
  import("./pages/HistoryPage").then((module) => ({ default: module.HistoryPage })),
);

function LegacySessionRedirect() {
  const { id } = useParams();
  return <Navigate to={`/sessions/${encodeURIComponent(id ?? "")}`} replace />;
}

export default function App() {
  return (
    <BrowserRouter>
      <AppProvider>
        <Routes>
          <Route element={<AppShell />}>
            <Route path="/" element={<HomePage />} />
            <Route path="/projects/:id" element={<ProjectWorkspace />} />
            <Route
              path="/projects/:id/sessions/:sessionId"
              element={<ProjectWorkspace />}
            />
            <Route path="/sessions/:id" element={<ProjectWorkspace />} />
            <Route path="/sessions/:id/report" element={<ReportPage />} />
            <Route path="/session/:id" element={<LegacySessionRedirect />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="/tools" element={<ToolsPage />} />
            <Route path="/assets" element={<AssetsPage />} />
            <Route path="/history" element={<HistoryPage />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </AppProvider>
    </BrowserRouter>
  );
}
