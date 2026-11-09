import AsyncStorage from '@react-native-async-storage/async-storage';
import { getDefaultApiBaseUrl } from './api';

const STORAGE_KEY = 'foodoralq.customer.v1';

export type Language = 'ar' | 'en';

export type Restaurant = {
  id: string;
  name: string;
  available: boolean;
  rating?: string | number | null;
  area?: string | null;
  distance?: string | number | null;
  image_url?: string | null;
};

export type MenuProduct = {
  name: string;
  price: number;
  available: boolean;
  description?: string;
  image_url?: string | null;
  addons?: Array<{ name: string; price?: number }>;
};

export type MenuCategory = {
  name: string;
  products: MenuProduct[];
};

export type CartItem = {
  restaurantId: string;
  restaurantName: string;
  category: string;
  name: string;
  price: number;
  quantity: number;
};

export type CustomerOrder = {
  id: string;
  submissionId: string;
  trackingToken: string;
  restaurantId: string;
  restaurantName: string;
  items: CartItem[];
  total: number;
  status: string;
  createdAt: string;
};

export type PendingSubmission = {
  id: string;
  fingerprint: string;
};

export type CustomerProfile = {
  name: string;
  phone: string;
  address: string;
  notes: string;
};

export type CustomerData = {
  language: Language;
  apiBaseUrl: string;
  favorites: string[];
  cart: CartItem[];
  orders: CustomerOrder[];
  profile: CustomerProfile;
  pendingSubmission: PendingSubmission | null;
};

export const emptyCustomerData: CustomerData = {
  language: 'ar',
  apiBaseUrl: getDefaultApiBaseUrl(),
  favorites: [],
  cart: [],
  orders: [],
  profile: { name: '', phone: '', address: '', notes: '' },
  pendingSubmission: null,
};

export async function loadCustomerData(): Promise<CustomerData> {
  try {
    const raw = await AsyncStorage.getItem(STORAGE_KEY);
    if (!raw) return emptyCustomerData;
    const parsed = JSON.parse(raw) as Partial<CustomerData>;
    return {
      ...emptyCustomerData,
      ...parsed,
      language: parsed.language === 'en' ? 'en' : 'ar',
      apiBaseUrl:
        typeof parsed.apiBaseUrl === 'string' && parsed.apiBaseUrl.trim()
          ? parsed.apiBaseUrl
          : getDefaultApiBaseUrl(),
      favorites: Array.isArray(parsed.favorites) ? parsed.favorites.filter((value) => typeof value === 'string') : [],
      cart: Array.isArray(parsed.cart) ? parsed.cart : [],
      orders: Array.isArray(parsed.orders) ? parsed.orders : [],
      profile:
        parsed.profile && typeof parsed.profile === 'object'
          ? { ...emptyCustomerData.profile, ...parsed.profile }
          : emptyCustomerData.profile,
      pendingSubmission:
        parsed.pendingSubmission &&
        typeof parsed.pendingSubmission.id === 'string' &&
        typeof parsed.pendingSubmission.fingerprint === 'string'
          ? parsed.pendingSubmission
          : null,
    };
  } catch {
    return emptyCustomerData;
  }
}

export async function saveCustomerData(data: CustomerData): Promise<void> {
  await AsyncStorage.setItem(STORAGE_KEY, JSON.stringify(data));
}
