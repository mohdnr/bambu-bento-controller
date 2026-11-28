import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles.css";

// Theme: saved choice, else follow the system.
const saved = localStorage.getItem("theme");
const light = saved ? saved === "light" : window.matchMedia("(prefers-color-scheme: light)").matches;
document.documentElement.classList.toggle("light", light);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
