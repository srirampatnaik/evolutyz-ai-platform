export default function Template({ children }: { children: React.ReactNode }) {
  // re-mounted on every navigation: a short fade-in (disabled automatically under prefers-reduced-motion)
  return <div className="animate-fade-in">{children}</div>;
}
