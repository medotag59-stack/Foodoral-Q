export type ApiError = Error & {
  code?: string;
  status?: number;
};

export function getDefaultApiBaseUrl(): string {
  const configured = process.env.EXPO_PUBLIC_FOODORALQ_API_URL?.trim();
  if (configured) return configured.replace(/\/+$/, '');

  const replitDomain = process.env.EXPO_PUBLIC_DOMAIN?.trim();
  if (replitDomain) return `https://${replitDomain}:5000`;

  return 'http://127.0.0.1:5000';
}

export async function apiRequest<T>(
  baseUrl: string,
  path: string,
  init?: RequestInit,
): Promise<T> {
  const base = baseUrl.trim().replace(/\/+$/, '');
  if (!base) {
    throw new Error('Set the FoodoralQ server address in Settings.');
  }

  let response: Response;
  try {
    response = await fetch(`${base}${path}`, {
      ...init,
      headers: {
        Accept: 'application/json',
        ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
        ...init?.headers,
      },
    });
  } catch {
    throw new Error('Could not reach the FoodoralQ server. Check the server URL and connection.');
  }

  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }

  if (!response.ok) {
    const code =
      body && typeof body === 'object' && 'error' in body
        ? String(body.error)
        : `http_${response.status}`;
    const error = new Error(code) as ApiError;
    error.code = code;
    error.status = response.status;
    throw error;
  }

  return body as T;
}

export function errorMessage(error: unknown, language: 'ar' | 'en'): string {
  const code =
    error && typeof error === 'object' && 'code' in error
      ? String(error.code)
      : error instanceof Error
        ? error.message
        : '';

  const messages: Record<string, [string, string]> = {
    order_intake_disabled: ['استقبال الطلبات متوقف مؤقتاً.', 'Online ordering is temporarily disabled.'],
    bot_worker_unavailable: ['عامل الطلبات غير متاح حالياً. حاول لاحقاً.', 'The order service is unavailable. Try again later.'],
    consent_required: ['يرجى الموافقة على إرسال بيانات الطلب.', 'Please consent to sharing your order details.'],
    invalid_phone: ['تحقق من رقم الهاتف.', 'Check the phone number.'],
    location_required: ['حدد موقع التوصيل أولاً.', 'Choose a delivery location first.'],
    invalid_location: ['تعذر التحقق من الموقع. أعد تحديده.', 'The location is invalid. Select it again.'],
    restaurant_unavailable: ['هذا المطعم لا يستقبل الطلبات حالياً.', 'This restaurant is not accepting orders.'],
    product_unavailable: ['إحدى الوجبات لم تعد متاحة. راجع المنيو.', 'A menu item is no longer available. Review the menu.'],
    unsupported_payment_method: ['طريقة الدفع غير مدعومة.', 'This payment method is not supported.'],
    empty_cart: ['السلة فارغة.', 'Your cart is empty.'],
    processing_failed: ['تعذر معالجة الطلب. تواصل مع المطعم قبل إعادة المحاولة.', 'The order could not be processed. Contact the restaurant before retrying.'],
  };

  const translated = messages[code];
  if (translated) return translated[language === 'ar' ? 0 : 1];
  if (error instanceof Error && error.message && !/^[a-z_]+$/.test(error.message)) {
    return error.message;
  }
  return language === 'ar'
    ? 'حدث خطأ أثناء الاتصال بالخادم. حاول مرة أخرى.'
    : 'A server connection error occurred. Please try again.';
}
