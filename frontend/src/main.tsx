import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError, keys } from "./lib/api";
import App from "./App";
import "./styles.css";
import "./styles_explorer.css";

const queryClient: QueryClient = new QueryClient({
  // A 401 anywhere means the session ended: re-check who is signed in, which routes to /login.
  queryCache: new QueryCache({
    onError: (err, query) => {
      if (err instanceof ApiError && err.status === 401 && query.queryKey[0] !== keys.me[0]) {
        queryClient.invalidateQueries({ queryKey: keys.me });
      }
    },
  }),
  defaultOptions: { queries: { refetchOnWindowFocus: false, retry: 1 } },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
