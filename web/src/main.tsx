import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";
import "./styles/polish.css";
import "./styles/workspace.css";
import "./styles/tools.css";
import "./styles/themes.css";
import "./styles/console.css";
import "./styles/report.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
