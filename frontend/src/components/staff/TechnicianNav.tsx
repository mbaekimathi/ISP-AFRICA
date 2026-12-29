import {
  ArrowRight,
  CirclePlus,
  Landmark,
  LifeBuoy,
  MessageSquare,
  Package,
  UserRound,
  Users,
} from "lucide-react";
import type { CSSProperties } from "react";
import { Link } from "react-router-dom";
import { clientPage } from "@/lib/accounts";
import { cn } from "@/lib/cn";
import { useAuth } from "@/providers/AuthProvider";

export const technicianLinks = [
  { label: "Chats", to: "/chat", icon: MessageSquare, tile: "icon-tile-success" },
  { label: "Tickets", to: "/tickets", icon: LifeBuoy, tile: "icon-tile-warning" },
  { label: "New client onboarding", to: "/onboard", icon: CirclePlus, tile: "icon-tile-accent" },
  { label: "Materials", to: "/materials", icon: Package, tile: "icon-tile-info" },
  { label: "My account", to: "/account", icon: UserRound, tile: "icon-tile-primary" },
];

export const customercareLinks = [
  { label: "Chats", to: "/chat", icon: MessageSquare, tile: "icon-tile-success" },
  { label: "Tickets", to: "/tickets", icon: LifeBuoy, tile: "icon-tile-warning" },
  { label: "Clients", to: "/clients", icon: Users, tile: "icon-tile-info" },
  { label: "Accounts", to: "/accounts", icon: Landmark, tile: "icon-tile-primary" },
];

export const salesLinks = [
  { label: "Chats", to: "/chat", icon: MessageSquare, tile: "icon-tile-success" },
  { label: "Tickets", to: "/tickets", icon: LifeBuoy, tile: "icon-tile-warning" },
];

function StaffMobileNav({ links }: { links: typeof technicianLinks }) {
  const { user } = useAuth();
  if (!user) return null;
  return (
    <nav className="mt-10 lg:hidden" aria-label="Staff menu">
      <div className="section-heading mb-3">
        <h2>Jump to</h2>
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {links.map((item, index) => (
          <Link
            key={item.to}
            to={clientPage(user, item.to)}
            className="panel hover-lift animate-rise group flex items-center gap-3 p-4"
            style={{ "--rise-delay": `${index * 50}ms` } as CSSProperties}
          >
            <span className={cn("icon-tile h-10 w-10", item.tile)} aria-hidden="true">
              <item.icon className="h-5 w-5" />
            </span>
            <span className="min-w-0 flex-1 truncate text-sm font-semibold">{item.label}</span>
            <ArrowRight
              className="h-4 w-4 shrink-0 text-muted-foreground transition duration-fast ease-out group-hover:translate-x-0.5 group-hover:text-primary"
              aria-hidden="true"
            />
          </Link>
        ))}
      </div>
    </nav>
  );
}

export function TechnicianMobileNav() {
  return <StaffMobileNav links={technicianLinks} />;
}

export function CustomerCareMobileNav() {
  return <StaffMobileNav links={customercareLinks} />;
}

export function SalesMobileNav() {
  return <StaffMobileNav links={salesLinks} />;
}
