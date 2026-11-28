"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { ModelsView } from "@/components/views/ModelsView";

function One() {
  return <ModelsView model={useSearchParams().get("model")} />;
}

export default function Models() {
  return (
    <Suspense fallback={null}>
      <One />
    </Suspense>
  );
}
