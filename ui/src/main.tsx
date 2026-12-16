import { createRoot } from "react-dom/client";
import { Broken } from "./components/Broken.tsx";
import { Window } from "./components/Window.tsx";
import { App, setApp } from "./store.ts";
import { makeTransport } from "./transport.ts";
import "./style.css";

const app = new App(makeTransport());
setApp(app);
createRoot(document.getElementById("root")!).render(<Broken><Window /></Broken>);
app.start();
