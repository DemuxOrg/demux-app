/** `/profile`: edit first and last name, see the sign-in email and every inbox Demux reads (one per workspace). */
import type { Metadata } from "next";
import { PageTransition } from "@/components/motion/PageTransition";
import { ProfileScreen } from "@/components/profile/ProfileScreen";

export const metadata: Metadata = { title: "Profile" };

export default function ProfilePage() {
  return (
    <PageTransition>
      <ProfileScreen />
    </PageTransition>
  );
}
