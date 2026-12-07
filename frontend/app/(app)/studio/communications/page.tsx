"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { CommunicationsView } from "@/components/views/CommunicationsView";

function Content() {
  return <CommunicationsView household={useSearchParams().get("household")} />;
}

export default function Communications() {
  return <Suspense><Content /></Suspense>;
}
