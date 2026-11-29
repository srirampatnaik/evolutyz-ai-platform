// Practical, Evolutyz-relevant ways to begin an article. Used by Home and by the Blog Writer composer (/blog?starter=<n>).
export interface Starter { title: string; topic: string; audience: string; brief: string }
export const STARTERS: Starter[] = [
  { title: "AI-powered quality engineering", topic: "How AI-powered quality engineering helps enterprises release faster with confidence", audience: "CTOs, VPs of Engineering and QA leaders at enterprise companies",
    brief: "Explain where AI-powered automation fits into quality engineering and what technology leaders should consider before adopting it. Keep claims modest and grounded in Evolutyz's services." },
  { title: "Enterprise digital transformation", topic: "What a practical enterprise digital transformation roadmap looks like", audience: "Enterprise technology and transformation leaders",
    brief: "Outline a pragmatic approach to digital transformation: where to start, how to sequence modernization, and how to keep delivery quality high along the way." },
  { title: "Modernizing legacy applications", topic: "Modernizing legacy applications without disrupting the business", audience: "Enterprise platform and engineering teams",
    brief: "Discuss approaches to modernizing legacy platforms while the business keeps running, and how engineering discipline reduces risk." },
  { title: "Data and AI engineering", topic: "Building the data foundations that enterprise AI depends on", audience: "Chief Data Officers, data and AI engineering leaders",
    brief: "Explain why data engineering foundations determine whether AI initiatives succeed, and what good looks like at enterprise scale." },
  { title: "Industry thought leadership", topic: "How engineering partnerships help regulated industries adopt AI responsibly", audience: "Senior technology leaders in enterprise and regulated industries",
    brief: "Write a thought-leadership piece on adopting AI responsibly in complex industries, focusing on engineering practices and governance rather than hype." },
];
