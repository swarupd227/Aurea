"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { AdviceFileView } from "@/components/views/AdviceFileView";

function One() {
  const params = useSearchParams();
  return <AdviceFileView household={params.get("household")} tab={params.get("tab")} />;
}

export default function AdviceFile() {
  return (
    <Suspense fallback={null}>
      <One />
    </Suspense>
  );
}
