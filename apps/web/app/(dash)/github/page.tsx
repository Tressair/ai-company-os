import { Later } from "@/components/later";

export default function Page() {
  return <Later title="GitHub Integration" what={["Agent branches and draft pull requests per project", "QA results next to each pull request", "Links to review and merge on GitHub (merging stays yours)"]} now={{ label: "Set a repository per project", href: "/projects" }} />;
}
