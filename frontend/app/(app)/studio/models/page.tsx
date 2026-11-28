"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { ModelsView } from "@/components/views/ModelsView";

function One() {
  const query = useSearchParams();
  return <ModelsView model={query.get("model")} tab={query.get("tab")} campaign={query.get("campaign")} />;
}

export default function Models() {
  return (
    <Suspense fallback={null}>
      <One />
    </Suspense>
  );
}
