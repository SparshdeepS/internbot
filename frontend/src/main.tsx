import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles.css";
import { Toasts } from "./ui";

createRoot(document.getElementById("root")!).render(<StrictMode><Toasts><App /></Toasts></StrictMode>);
