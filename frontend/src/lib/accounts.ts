import { apiRequest, withProfilePhoto } from "@/lib/api";

export type AccountInput = {
  firstName: string;
  lastName: string;
  username: string;
  email: string;
  phone: string;
  loginCode: string;
  password: string;
  photoDataUrl: string;
};

export type AccountStatus = "pending" | "approved" | "suspended";

export type AccountDelegate = {
  kind: "isp-employee" | "staff";
  id?: string;
  name: string;
  title: string;
  role?: "isp-technician" | "isp-customercare" | "isp-manager" | "isp-sales" | null;
};

export type PublicAccount = {
  id: string;
  firstName: string;
  lastName: string;
  username: string;
  email: string;
  phone: string;
  loginCode: string;
  photoDataUrl: string;
  status: AccountStatus;
  clientCode: string | null;
  dashboardCode: string | null;
  advertsEnabled: boolean;
  delegate?: AccountDelegate | null;
};

export function clientPage(
  account: Pick<PublicAccount, "dashboardCode"> & { delegate?: AccountDelegate | null },
  path: string,
) {
  const suffix = path.startsWith("/") ? path : `/${path}`;
  const role = account.delegate?.kind === "isp-employee" ? account.delegate.role : null;
  const base = `${role ? `/${role}` : ""}${account.dashboardCode ? `/${account.dashboardCode}` : ""}`;
  return `${base}${suffix}`;
}

export function clientHomePath(account: Pick<PublicAccount, "dashboardCode">) {
  return clientPage(account, "/dashboard");
}

export async function readSession(): Promise<PublicAccount | null> {
  try {
    const body = await apiRequest<{ account: PublicAccount | null }>("/api/client/session");
    return body.account ? withProfilePhoto(body.account) : null;
  } catch {
    return null;
  }
}

export async function registerAccount(input: AccountInput): Promise<PublicAccount> {
  const body = await apiRequest<{ account: PublicAccount }>("/api/client/register", {
    method: "POST",
    body: JSON.stringify(input),
  });
  return withProfilePhoto(body.account);
}

export async function updateAccountProfile(input: AccountInput): Promise<PublicAccount> {
  const body = await apiRequest<{ account: PublicAccount }>("/api/client/profile", {
    method: "POST",
    body: JSON.stringify(input),
  });
  return withProfilePhoto(body.account);
}

export type LoginCodeCheck = {
  loginCode: string;
  available: boolean;
  reason: string;
};

export async function checkLoginCode(
  loginCode: string,
  kind: "client" | "employee" | "staff" = "client",
  exclude = "",
): Promise<LoginCodeCheck> {
  const params = new URLSearchParams({ code: loginCode, kind });
  if (exclude) params.set("exclude", exclude);
  return apiRequest<LoginCodeCheck>(`/api/login-code/check?${params}`);
}

export async function loginWithCode(loginCode: string, password: string): Promise<PublicAccount> {
  const body = await apiRequest<{ account: PublicAccount }>("/api/client/login", {
    method: "POST",
    body: JSON.stringify({ loginCode, password }),
  });
  return withProfilePhoto(body.account);
}

export async function listAccountsForReview(): Promise<PublicAccount[]> {
  const body = await apiRequest<{ accounts: PublicAccount[] }>("/api/client/reviews");
  return body.accounts.map(withProfilePhoto);
}

export async function approveAccount(id: string): Promise<PublicAccount> {
  const body = await apiRequest<{ account: PublicAccount }>("/api/client/approve", {
    method: "POST",
    body: JSON.stringify({ id }),
  });
  return withProfilePhoto(body.account);
}

export async function logoutAccount() {
  await apiRequest("/api/client/logout", { method: "POST", body: "{}" });
}

export async function enterClientPortal(id: string): Promise<PublicAccount> {
  const body = await apiRequest<{ account: PublicAccount }>("/api/director/clients/enter", {
    method: "POST",
    body: JSON.stringify({ id }),
  });
  return withProfilePhoto(body.account);
}

export async function setAccountStatus(id: string, status: "approved" | "suspended"): Promise<PublicAccount> {
  const body = await apiRequest<{ account: PublicAccount }>("/api/director/clients/status", {
    method: "POST",
    body: JSON.stringify({ id, status }),
  });
  return withProfilePhoto(body.account);
}

export async function setClientAdverts(id: string, enabled: boolean): Promise<PublicAccount> {
  const body = await apiRequest<{ account: PublicAccount }>("/api/director/clients/adverts", {
    method: "POST",
    body: JSON.stringify({ id, enabled }),
  });
  return withProfilePhoto(body.account);
}

export async function updateClientAccount(id: string, input: AccountInput): Promise<PublicAccount> {
  const body = await apiRequest<{ account: PublicAccount }>("/api/director/clients/update", {
    method: "POST",
    body: JSON.stringify({ id, ...input }),
  });
  return withProfilePhoto(body.account);
}

export async function deleteClientAccount(id: string): Promise<void> {
  await apiRequest("/api/director/clients/delete", {
    method: "POST",
    body: JSON.stringify({ id }),
  });
}

type PackageImageOptions = {
  width?: number;
  height?: number;
  quality?: number;
  maxLength?: number;
};

export function fileToPackageImage(file: File, options: PackageImageOptions = {}) {
  return new Promise<string>((resolve, reject) => {
    if (!file.type.startsWith("image/")) {
      reject(new Error("Choose an image file."));
      return;
    }
    if (file.size > 8 * 1024 * 1024) {
      reject(new Error("Choose an image smaller than 8 MB."));
      return;
    }
    // Pay-page thumbs render at ~58×44; keep enough pixels for admin
    // previews without shipping 640×360 JPEGs over captive links.
    // Advert callers pass the larger banner size explicitly.
    const width = options.width ?? 320;
    const height = options.height ?? 180;
    const quality = options.quality ?? 0.72;
    const maxLength = options.maxLength ?? 120_000;
    const image = new Image();
    const url = URL.createObjectURL(file);
    image.onload = () => {
      const canvas = document.createElement("canvas");
      canvas.width = width;
      canvas.height = height;
      const context = canvas.getContext("2d");
      if (!context) {
        URL.revokeObjectURL(url);
        reject(new Error("Could not read that image."));
        return;
      }
      const scale = Math.max(width / image.width, height / image.height);
      const drawnWidth = image.width * scale;
      const drawnHeight = image.height * scale;
      context.drawImage(image, (width - drawnWidth) / 2, (height - drawnHeight) / 2, drawnWidth, drawnHeight);
      URL.revokeObjectURL(url);
      const dataUrl = canvas.toDataURL("image/jpeg", quality);
      if (dataUrl.length > maxLength) {
        reject(new Error("Choose a simpler image. That one is too large to save."));
        return;
      }
      resolve(dataUrl);
    };
    image.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error("Could not read that image."));
    };
    image.src = url;
  });
}

export const ADVERT_IMAGE_OPTIONS: PackageImageOptions = {
  width: 640,
  height: 360,
  quality: 0.82,
  maxLength: 200_000,
};

function fileToSquareImage(file: File, size: number) {
  return new Promise<string>((resolve, reject) => {
    if (!file.type.startsWith("image/")) {
      reject(new Error("Choose an image file."));
      return;
    }
    if (file.size > 8 * 1024 * 1024) {
      reject(new Error("Choose an image smaller than 8 MB."));
      return;
    }

    const image = new Image();
    const url = URL.createObjectURL(file);
    image.onload = () => {
      const canvas = document.createElement("canvas");
      canvas.width = size;
      canvas.height = size;
      const context = canvas.getContext("2d");
      if (!context) {
        URL.revokeObjectURL(url);
        reject(new Error("Could not read that image."));
        return;
      }
      const scale = Math.max(size / image.width, size / image.height);
      const width = image.width * scale;
      const height = image.height * scale;
      context.drawImage(image, (size - width) / 2, (size - height) / 2, width, height);
      URL.revokeObjectURL(url);
      resolve(canvas.toDataURL("image/jpeg", 0.82));
    };
    image.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error("Could not read that image."));
    };
    image.src = url;
  });
}

export function fileToProfilePhoto(file: File) {
  return fileToSquareImage(file, 256);
}

export function fileToCompanyLogo(file: File) {
  return fileToSquareImage(file, 256);
}
