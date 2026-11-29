"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { ConsentsView } from "@/components/views/ConsentsView";

function One() {
  const query = useSearchParams();
  return <ConsentsView household={query.get("household")} tab={query.get("tab")} />;
}

export default function Consents() {
  return (
    <Suspense fallback={null}>
      <One />
    </Suspense>
  );
}
