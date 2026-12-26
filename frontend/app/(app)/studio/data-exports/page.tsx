"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { DataExportsView } from "@/components/views/DataExportsView";

function One() {
  const query = useSearchParams();
  return <DataExportsView household={query.get("household")} request={query.get("request")} />;
}

export default function DataExports() {
  return (
    <Suspense fallback={null}>
      <One />
    </Suspense>
  );
}
