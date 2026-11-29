import type { Metadata } from "next";
import { AppShell } from "@/components/shell/AppShell";
import { AuthProvider } from "@/components/auth/AuthProvider";
import "./globals.css";

export const metadata: Metadata = {
  title: "Evolutyz AI Studio",
  description: "Evolutyz AI Studio: marketing content written from the Evolutyz Brain, reviewed by people.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-canvas text-ink">
        <AuthProvider>
          <AppShell demoLabel={process.env.NEXT_PUBLIC_DEMO_LABEL || undefined}>{children}</AppShell>
        </AuthProvider>
      </body>
    </html>
  );
}
