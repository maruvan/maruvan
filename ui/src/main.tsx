import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App.tsx";
import { call } from "./api/client.ts";
import { newClient } from "./api/queries.ts";
import { browserLanguage, showTheme, startTexts } from "./i18n.ts";
import { openSession, token } from "./session.ts";
import "./styles.css";

async function start(): Promise<void> {
  const client = newClient();
  let language = browserLanguage();
  try {
    await openSession();
    if (token() !== null) {
      const status = await call("status");
      client.setQueryData(["status"], status);
      language = status.language;
      showTheme(status.theme);
    }
  } catch {
    // the page says what is wrong itself: no access, or no answer
  }
  await startTexts(language);
  createRoot(document.getElementById("root") as HTMLElement).render(
    <StrictMode>
      <QueryClientProvider client={client}>
        <App />
      </QueryClientProvider>
    </StrictMode>,
  );
}

void start();
