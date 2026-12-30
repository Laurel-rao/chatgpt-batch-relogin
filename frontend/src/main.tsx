import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import { Toaster } from "sonner"

import "./index.css"
import App from "./App.tsx"
import { ThemeProvider, useTheme } from "@/components/theme-provider.tsx"
import { TooltipProvider } from "@/components/ui/tooltip"

function ThemedToaster() {
  const { theme } = useTheme()
  return <Toaster theme={theme} richColors closeButton />
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ThemeProvider defaultTheme="system">
      <TooltipProvider>
        <App />
        <ThemedToaster />
      </TooltipProvider>
    </ThemeProvider>
  </StrictMode>
)
