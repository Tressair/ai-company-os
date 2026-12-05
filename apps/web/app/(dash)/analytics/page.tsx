import { Later } from "@/components/later";

export default function Page() {
  return <Later title="Analytics" what={["Execution times, API usage and estimated costs over time", "QA pass rate, failures, knowledge updates", "Daily and weekly reports"]} now={{ label: "Today's totals are on the Command Center", href: "/" }} />;
}
