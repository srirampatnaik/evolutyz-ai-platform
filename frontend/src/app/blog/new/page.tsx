import { redirect } from "next/navigation";

// The creation experience now lives on /blog (the Blog Writer landing). Old links keep working.
export default function NewBlogDraftRedirect() {
  redirect("/blog");
}
