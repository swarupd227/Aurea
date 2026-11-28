"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { FinancialPlanView } from "@/components/views/FinancialPlanView";

function One() {
  const params = useSearchParams();
  return <FinancialPlanView household={params.get("household")} tab={params.get("tab")} />;
}

export default function FinancialPlan() {
  return (
    <Suspense fallback={null}>
      <One />
    </Suspense>
  );
}
