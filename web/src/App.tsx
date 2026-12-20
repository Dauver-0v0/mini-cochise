import { BrowserRouter, Navigate, Route, Routes, useParams } from "react-router-dom";
import { AppProvider } from "./state";
import { AppShell } from "./shell/AppShell";
import { HomePage } from "./pages/HomePage";
import { ProjectWorkspace } from "./pages/ProjectWorkspace";
import { SettingsPage } from "./pages/SettingsPage";
import { ReportPage } from "./pages/ReportPage";
import { ToolsPage } from "./pages/ToolsPage";
import { AssetsPage } from "./pages/AssetsPage";
import { HistoryPage } from "./pages/HistoryPage";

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
