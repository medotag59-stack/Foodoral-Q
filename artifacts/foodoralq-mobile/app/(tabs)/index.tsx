import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ActivityIndicator,
  Image,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import * as Location from 'expo-location';
import { SafeAreaView } from 'react-native-safe-area-context';
import { apiRequest, errorMessage } from '@/services/api';
import {
  CartItem,
  CustomerData,
  CustomerOrder,
  Language,
  MenuCategory,
  MenuProduct,
  Restaurant,
  emptyCustomerData,
  loadCustomerData,
  saveCustomerData,
} from '@/services/storage';
import colors from '@/constants/colors';

type Screen =
  | 'restaurants'
  | 'restaurant'
  | 'product'
  | 'cart'
  | 'checkout'
  | 'confirmation'
  | 'tracking'
  | 'orders'
  | 'favorites'
  | 'account';

type LocationPoint = { lat: number; lon: number };
type TrackingOrder = {
  order_id: string;
  restaurant_name: string;
  status: string;
  total: number;
  items: Array<{ name: string; qty: number; price: number }>;
};
type Submission = {
  status: 'pending' | 'processing' | 'accepted' | 'rejected';
  order_id?: string | null;
  tracking_token?: string | null;
  error?: string | null;
};

const brand = {
  green: '#0d2b24',
  green2: '#1e7654',
  gold: '#f2b84b',
  background: '#f4f6f3',
  card: '#ffffff',
  ink: '#17231f',
  muted: '#718078',
  line: '#e7ebe8',
  danger: '#c0392b',
};

const statusLabels: Record<string, [string, string]> = {
  new: ['تم استلام الطلب', 'Order received'],
  preparing: ['قيد التحضير', 'Preparing'],
  ready: ['جاهز', 'Ready'],
  completed: ['تم التسليم', 'Delivered'],
  cancelled: ['ملغي', 'Cancelled'],
};
const MAX_LINE_QUANTITY = 99;
const MAX_ORDER_QUANTITY = 200;

function newId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID();
  }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (character) => {
    const random = Math.floor(Math.random() * 16);
    return (character === 'x' ? random : (random & 0x3) | 0x8).toString(16);
  });
}

function productImage(product: MenuProduct | Restaurant): string | undefined {
  const candidate = product.image_url;
  return typeof candidate === 'string' && /^https?:\/\//i.test(candidate)
    ? candidate
    : undefined;
}

function toLatinDigits(value: string): string {
  return value
    .replace(/[٠-٩]/g, (digit) => String('٠١٢٣٤٥٦٧٨٩'.indexOf(digit)))
    .replace(/[۰-۹]/g, (digit) => String('۰۱۲۳۴۵۶۷۸۹'.indexOf(digit)));
}

function money(value: number, language: Language): string {
  const amount = Math.max(0, Number(value) || 0).toLocaleString(
    language === 'ar' ? 'ar-IQ' : 'en-US',
  );
  return `${amount} ${language === 'ar' ? 'د.ع' : 'IQD'}`;
}

function statusText(status: string, language: Language): string {
  const item = statusLabels[status];
  return item ? item[language === 'ar' ? 0 : 1] : status;
}

function errorLabel(code: string | null | undefined, language: Language): string {
  if (!code) return language === 'ar' ? 'تعذر إكمال الطلب.' : 'The order could not be completed.';
  const labels: Record<string, [string, string]> = {
    processing_failed: ['تعذر معالجة الطلب. تواصل مع المطعم قبل إعادة المحاولة.', 'The order could not be processed. Contact the restaurant before retrying.'],
    restaurant_unavailable: ['المطعم لا يستقبل الطلبات حالياً.', 'The restaurant is not accepting orders.'],
    product_unavailable: ['إحدى الوجبات لم تعد متاحة؛ راجع المنيو.', 'A menu item is no longer available. Review the menu.'],
    invalid_phone: ['تحقق من رقم الهاتف.', 'Check the phone number.'],
    invalid_location: ['تحقق من موقع التوصيل.', 'Check the delivery location.'],
    location_required: ['حدد موقع التوصيل.', 'Choose a delivery location.'],
  };
  const found = labels[code];
  return found ? found[language === 'ar' ? 0 : 1] : errorMessage({ code }, language);
}

export default function CustomerHomeScreen() {
  const [customer, setCustomer] = useState<CustomerData>(emptyCustomerData);
  const [ready, setReady] = useState(false);
  const [screen, setScreen] = useState<Screen>('restaurants');
  const [restaurants, setRestaurants] = useState<Restaurant[]>([]);
  const [restaurantError, setRestaurantError] = useState('');
  const [loadingRestaurants, setLoadingRestaurants] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [restaurantQuery, setRestaurantQuery] = useState('');
  const [menuQuery, setMenuQuery] = useState('');
  const [favoriteMeals, setFavoriteMeals] = useState<
    Array<{ restaurant: Restaurant; category: string; product: MenuProduct }>
  >([]);
  const [loadingFavoriteMeals, setLoadingFavoriteMeals] = useState(false);
  const [restaurant, setRestaurant] = useState<Restaurant | null>(null);
  const [categories, setCategories] = useState<MenuCategory[]>([]);
  const [menuError, setMenuError] = useState('');
  const [loadingMenu, setLoadingMenu] = useState(false);
  const [activeCategory, setActiveCategory] = useState('');
  const [selectedProduct, setSelectedProduct] = useState<MenuProduct | null>(null);
  const [locationPoint, setLocationPoint] = useState<LocationPoint | null>(null);
  const [locationBusy, setLocationBusy] = useState(false);
  const [deliveryMethod, setDeliveryMethod] = useState<'delivery' | 'pickup'>('delivery');
  const [consent, setConsent] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitMessage, setSubmitMessage] = useState('');
  const [acceptedOrder, setAcceptedOrder] = useState<CustomerOrder | null>(null);
  const [trackingToken, setTrackingToken] = useState('');
  const [tracking, setTracking] = useState<TrackingOrder | null>(null);
  const [trackingError, setTrackingError] = useState('');
  const [apiUrlDraft, setApiUrlDraft] = useState('');
  const [toast, setToast] = useState('');

  const language = customer.language;
  const rtl = language === 'ar';
  const t = useCallback(
    (ar: string, en: string) => (rtl ? ar : en),
    [rtl],
  );
  const textAlign = rtl ? 'right' : 'left';

  const persist = useCallback((patch: Partial<CustomerData>) => {
    setCustomer((previous) => {
      const next = { ...previous, ...patch };
      void saveCustomerData(next).catch(() => {
        setToast(language === 'ar' ? 'تعذر حفظ الإعدادات على هذا الجهاز.' : 'Could not save settings on this device.');
      });
      return next;
    });
  }, [language]);

  const showToast = useCallback((message: string) => {
    setToast(message);
    setTimeout(() => setToast(''), 2600);
  }, []);

  useEffect(() => {
    let mounted = true;
    void loadCustomerData().then((stored) => {
      if (!mounted) return;
      const next = {
        ...stored,
        apiBaseUrl: stored.apiBaseUrl || emptyCustomerData.apiBaseUrl,
      };
      setCustomer(next);
      setApiUrlDraft(next.apiBaseUrl);
      setReady(true);
    });
    return () => {
      mounted = false;
    };
  }, []);

  const loadRestaurants = useCallback(async (pullToRefresh = false) => {
    if (!ready) return;
    if (pullToRefresh) setRefreshing(true);
    else setLoadingRestaurants(true);
    setRestaurantError('');
    try {
      const response = await apiRequest<{ restaurants?: Restaurant[] }>(
        customer.apiBaseUrl,
        '/api/restaurants',
      );
      if (!response || !Array.isArray(response.restaurants)) {
        throw new Error('The restaurant response has an unsupported format.');
      }
      setRestaurants(response.restaurants);
    } catch (error) {
      setRestaurantError(errorMessage(error, language));
      setRestaurants([]);
    } finally {
      setLoadingRestaurants(false);
      setRefreshing(false);
    }
  }, [customer.apiBaseUrl, language, ready]);

  useEffect(() => {
    void loadRestaurants();
  }, [loadRestaurants]);

  useEffect(() => {
    if (Platform.OS === 'web' && typeof document !== 'undefined') {
      document.documentElement.lang = language;
      document.documentElement.dir = rtl ? 'rtl' : 'ltr';
    }
  }, [language, rtl]);

  const updateProfileField = (key: keyof CustomerData['profile'], value: string) => {
    persist({ profile: { ...customer.profile, [key]: value } });
  };

  const selectRestaurant = async (picked: Restaurant) => {
    if (customer.cart.length && customer.cart.some((item) => item.restaurantId !== picked.id)) {
      showToast(t('أفرغ السلة قبل اختيار مطعم آخر.', 'Empty the cart before choosing another restaurant.'));
      return;
    }
    setRestaurant(picked);
    setCategories([]);
    setActiveCategory('');
    setMenuError('');
    setMenuQuery('');
    setLoadingMenu(true);
    setScreen('restaurant');
    try {
      const response = await apiRequest<{
        restaurant?: Restaurant;
        categories?: MenuCategory[];
      }>(customer.apiBaseUrl, `/api/restaurants/${encodeURIComponent(picked.id)}/menu`);
      if (!Array.isArray(response?.categories)) {
        throw new Error('The menu response has an unsupported format.');
      }
      setRestaurant(response.restaurant || picked);
      setCategories(response.categories);
      setActiveCategory(response.categories[0]?.name || '');
    } catch (error) {
      setMenuError(errorMessage(error, language));
    } finally {
      setLoadingMenu(false);
    }
  };

  const cartTotal = useMemo(
    () => customer.cart.reduce((sum, item) => sum + item.price * item.quantity, 0),
    [customer.cart],
  );

  const toggleFavorite = (key: string) => {
    const next = customer.favorites.includes(key)
      ? customer.favorites.filter((favorite) => favorite !== key)
      : [...customer.favorites, key];
    persist({ favorites: next });
  };

  const productFavoriteKey = (item: MenuProduct, restaurantId: string) =>
    `p:${restaurantId}:${item.name}`;

  const changeQuantity = (item: CartItem, delta: number) => {
    if (delta > 0) {
      const current = customer.cart.find(
        (entry) =>
          entry.restaurantId === item.restaurantId &&
          entry.category === item.category &&
          entry.name === item.name,
      );
      const totalQuantity = customer.cart.reduce((sum, entry) => sum + entry.quantity, 0);
      if ((current?.quantity || 0) >= MAX_LINE_QUANTITY || totalQuantity >= MAX_ORDER_QUANTITY) {
        showToast(t('تم الوصول إلى الحد الأقصى للكمية.', 'The maximum order quantity has been reached.'));
        return;
      }
    }
    const next = customer.cart
      .map((current) =>
        current.restaurantId === item.restaurantId &&
        current.category === item.category &&
        current.name === item.name
          ? { ...current, quantity: current.quantity + delta }
          : current,
      )
      .filter((current) => current.quantity > 0);
    persist({ cart: next });
  };

  const addToCart = (product: MenuProduct) => {
    if (!restaurant || !product.available || product.price <= 0) return;
    if (customer.cart.some((item) => item.restaurantId !== restaurant.id)) {
      showToast(t('الطلبات في السلة يجب أن تكون من مطعم واحد.', 'A cart can contain items from one restaurant only.'));
      return;
    }
    const existing = customer.cart.find(
      (item) => item.restaurantId === restaurant.id && item.category === activeCategory && item.name === product.name,
    );
    const totalQuantity = customer.cart.reduce((sum, item) => sum + item.quantity, 0);
    if (
      (existing?.quantity || 0) >= MAX_LINE_QUANTITY ||
      (!existing && totalQuantity >= MAX_ORDER_QUANTITY)
    ) {
      showToast(t('تم الوصول إلى الحد الأقصى للكمية.', 'The maximum order quantity has been reached.'));
      return;
    }
    const next = existing
      ? customer.cart.map((item) =>
          item === existing ? { ...item, quantity: item.quantity + 1 } : item,
        )
      : [
          ...customer.cart,
          {
            restaurantId: restaurant.id,
            restaurantName: restaurant.name,
            category: activeCategory,
            name: product.name,
            price: product.price,
            quantity: 1,
          },
        ];
    persist({ cart: next });
    showToast(t('أضيفت الوجبة إلى السلة.', 'Added to cart.'));
  };

  const chooseCurrentLocation = async () => {
    setLocationBusy(true);
    setSubmitMessage('');
    try {
      const permission = await Location.requestForegroundPermissionsAsync();
      if (!permission.granted) {
        throw new Error(t('لم يتم السماح بالوصول إلى الموقع.', 'Location permission was not granted.'));
      }
      const position = await Location.getCurrentPositionAsync({
        accuracy: Location.Accuracy.Balanced,
      });
      setLocationPoint({
        lat: Number(position.coords.latitude.toFixed(6)),
        lon: Number(position.coords.longitude.toFixed(6)),
      });
    } catch (error) {
      setSubmitMessage(
        error instanceof Error && error.message
          ? error.message
          : t('تعذر تحديد الموقع. تحقق من إذن الموقع.', 'Could not get your location. Check location permission.'),
      );
    } finally {
      setLocationBusy(false);
    }
  };

  const openTracking = (token: string) => {
    setTrackingToken(token);
    setTracking(null);
    setTrackingError('');
    setScreen('tracking');
  };

  const refreshTracking = useCallback(async () => {
    if (!trackingToken) return;
    try {
      const result = await apiRequest<TrackingOrder>(
        customer.apiBaseUrl,
        `/api/web-orders/${encodeURIComponent(trackingToken)}`,
      );
      setTracking(result);
      setTrackingError('');
      const refreshed = customer.orders.map((order) =>
        order.trackingToken === trackingToken ? { ...order, status: result.status } : order,
      );
      if (refreshed.some((order, index) => order.status !== customer.orders[index]?.status)) {
        persist({ orders: refreshed });
      }
    } catch (error) {
      setTrackingError(errorMessage(error, language));
    }
  }, [customer.apiBaseUrl, customer.orders, language, persist, trackingToken]);

  useEffect(() => {
    if (screen !== 'tracking' || !trackingToken) return;
    void refreshTracking();
    const timer = setInterval(() => void refreshTracking(), 15000);
    return () => clearInterval(timer);
  }, [refreshTracking, screen, trackingToken]);

  const makeOrderPayload = (submissionId: string) => {
    const phone = toLatinDigits(customer.profile.phone).replace(/[ ().-]/g, '');
    return {
      submission_id: submissionId,
      restaurant_id: customer.cart[0]?.restaurantId || '',
      items: customer.cart.map((item) => ({
        category: item.category,
        name: item.name,
        qty: item.quantity,
      })),
      customer_name: customer.profile.name.trim(),
      phone,
      location: deliveryMethod === 'pickup' ? null : locationPoint,
      address: customer.profile.address.trim(),
      delivery_method: deliveryMethod,
      payment_method: 'cash',
      notes: customer.profile.notes.trim(),
      consent,
    };
  };

  const pollSubmission = async (submissionId: string): Promise<Submission> => {
    let last: Submission = { status: 'pending' };
    for (let attempt = 0; attempt < 40; attempt += 1) {
      last = await apiRequest<Submission>(
        customer.apiBaseUrl,
        `/api/order-submissions/${encodeURIComponent(submissionId)}`,
      );
      if (last.status === 'accepted' || last.status === 'rejected') return last;
      setSubmitMessage(
        last.status === 'processing'
          ? t('جارٍ معالجة الطلب...', 'Your order is being processed...')
          : t('تم إرسال الطلب، بانتظار المعالجة...', 'Order submitted. Waiting for processing...'),
      );
      await new Promise((resolve) => setTimeout(resolve, 3000));
    }
    return last;
  };

  const submitOrder = async () => {
    if (submitting) return;
    setSubmitMessage('');
    const name = customer.profile.name.trim();
    const phone = toLatinDigits(customer.profile.phone).replace(/[ ().-]/g, '');
    if (name.length < 2) {
      setSubmitMessage(t('اكتب الاسم بشكل صحيح.', 'Enter a valid name.'));
      return;
    }
    if (!/^\+?\d{8,15}$/.test(phone)) {
      setSubmitMessage(t('اكتب رقم هاتف من 8 إلى 15 رقماً.', 'Enter a phone number with 8–15 digits.'));
      return;
    }
    const orderRestaurant =
      restaurant ||
      restaurants.find((item) => item.id === customer.cart[0]?.restaurantId) ||
      null;
    if (!customer.cart.length || !orderRestaurant) {
      setSubmitMessage(t('السلة فارغة. أضف وجبة من المنيو أولاً.', 'Your cart is empty. Add an item from the menu first.'));
      return;
    }
    if (deliveryMethod === 'delivery' && !locationPoint) {
      setSubmitMessage(t('حدد موقع التوصيل قبل إرسال الطلب.', 'Choose a delivery location before submitting.'));
      return;
    }
    if (!consent) {
      setSubmitMessage(t('يجب الموافقة على إرسال بيانات الطلب.', 'Consent is required to send the order details.'));
      return;
    }

    const existingPending = customer.pendingSubmission;
    const provisionalPayload = makeOrderPayload(existingPending?.id || 'pending-id');
    const fingerprint = JSON.stringify({ ...provisionalPayload, submission_id: undefined });
    if (existingPending && existingPending.fingerprint !== fingerprint) {
      setSubmitMessage(
        t(
          'يوجد إرسال سابق غير محسوم. أعد المحاولة بنفس الطلب لتجنب التكرار.',
          'A previous submission is unresolved. Retry the same order to prevent duplicates.',
        ),
      );
      return;
    }
    const submissionId = existingPending?.id || newId();
    const pending = { id: submissionId, fingerprint };
    setSubmitting(true);
    setSubmitMessage(t('جارٍ إرسال الطلب...', 'Submitting your order...'));
    try {
      const payload = makeOrderPayload(submissionId);
      await saveCustomerData({ ...customer, pendingSubmission: pending });
      setCustomer((previous) => ({ ...previous, pendingSubmission: pending }));
      await apiRequest<{ status: string }>(customer.apiBaseUrl, '/api/orders', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      const result = await pollSubmission(submissionId);
      if (result.status === 'rejected') {
        const next = { ...customer, pendingSubmission: null };
        setCustomer(next);
        await saveCustomerData(next);
        setSubmitMessage(errorLabel(result.error, language));
        return;
      }
      if (result.status !== 'accepted' || !result.order_id || !result.tracking_token) {
        setSubmitMessage(
          t(
            'الطلب ما زال قيد المعالجة. أعد المحاولة لاحقاً من دون إنشاء إرسال جديد.',
            'The order is still processing. Retry later without creating a new submission.',
          ),
        );
        return;
      }

      const order: CustomerOrder = {
        id: String(result.order_id),
        submissionId,
        trackingToken: result.tracking_token,
        restaurantId: orderRestaurant.id,
        restaurantName: orderRestaurant.name,
        items: customer.cart,
        total: cartTotal,
        status: 'new',
        createdAt: new Date().toISOString(),
      };
      const orders = [
        order,
        ...customer.orders.filter((item) => item.submissionId !== submissionId),
      ].slice(0, 100);
      const nextCustomer = {
        ...customer,
        cart: [],
        orders,
        pendingSubmission: null,
      };
      await saveCustomerData(nextCustomer);
      setCustomer(nextCustomer);
      setAcceptedOrder(order);
      setTrackingToken(order.trackingToken);
      setScreen('confirmation');
      setSubmitMessage('');
      setConsent(false);
    } catch (error) {
      const status = error && typeof error === 'object' && 'status' in error
        ? Number(error.status)
        : 0;
      if (status >= 400 && status < 500) {
        const next = { ...customer, pendingSubmission: null };
        setCustomer(next);
        await saveCustomerData(next);
      }
      setSubmitMessage(errorMessage(error, language));
    } finally {
      setSubmitting(false);
    }
  };

  const reorder = async (order: CustomerOrder) => {
    const knownRestaurant = restaurants.find((item) => item.id === order.restaurantId);
    if (!knownRestaurant) {
      showToast(t('المطعم غير متاح حالياً.', 'This restaurant is not available right now.'));
      return;
    }
    try {
      const response = await apiRequest<{ categories?: MenuCategory[] }>(
        customer.apiBaseUrl,
        `/api/restaurants/${encodeURIComponent(order.restaurantId)}/menu`,
      );
      const menu = Array.isArray(response.categories) ? response.categories : [];
      const available = order.items.flatMap((oldItem) => {
        const category = menu.find((item) => item.name === oldItem.category);
        const product = category?.products.find(
          (item) => item.name === oldItem.name && item.available,
        );
        return product
          ? [{
              restaurantId: knownRestaurant.id,
              restaurantName: knownRestaurant.name,
              category: oldItem.category,
              name: oldItem.name,
              price: product.price,
              quantity: oldItem.quantity,
            }]
          : [];
      });
      if (!available.length) {
        showToast(t('لا توجد وجبات متاحة من هذا الطلب حالياً.', 'No items from this order are currently available.'));
        return;
      }
      setRestaurant(knownRestaurant);
      setCategories(menu);
      setActiveCategory(menu[0]?.name || '');
      persist({ cart: available });
      setScreen('cart');
      if (available.length !== order.items.length) {
        showToast(t('تمت إضافة الوجبات المتاحة فقط وبأسعار المنيو الحالية.', 'Only currently available items were added at current menu prices.'));
      }
    } catch (error) {
      showToast(errorMessage(error, language));
    }
  };

  const changeLanguage = (value: Language) => {
    persist({ language: value });
  };

  const saveApiUrl = () => {
    const value = apiUrlDraft.trim().replace(/\/+$/, '');
    if (!/^https?:\/\/[^/]+(?::\d+)?$/i.test(value)) {
      showToast(t('أدخل عنوان خادم صحيحاً يبدأ بـ http أو https.', 'Enter a valid server URL starting with http or https.'));
      return;
    }
    persist({ apiBaseUrl: value });
    showToast(t('تم حفظ عنوان الخادم.', 'Server address saved.'));
    setScreen('restaurants');
  };

  const renderImage = (uri: string | undefined, fallback: string, style: object) =>
    uri ? <Image source={{ uri }} style={style} resizeMode="cover" /> : (
      <View style={[style, styles.imageFallback]}>
        <Text style={styles.imageFallbackText}>{fallback}</Text>
      </View>
    );

  const renderHeader = () => (
    <View style={[styles.header, { direction: rtl ? 'rtl' : 'ltr' }]}>
      <View style={[styles.headerTop, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
        <Text style={styles.brandText}>
          Foodoral<Text style={styles.brandQ}>Q</Text>
        </Text>
        <Pressable
          accessibilityRole="button"
          style={styles.languageButton}
          onPress={() => changeLanguage(language === 'ar' ? 'en' : 'ar')}
        >
          <Text style={styles.languageButtonText}>{language === 'ar' ? 'English' : 'العربية'}</Text>
        </Pressable>
      </View>
      {screen === 'restaurants' || screen === 'restaurant' ? (
        <TextInput
          value={screen === 'restaurants' ? restaurantQuery : menuQuery}
          onChangeText={screen === 'restaurants' ? setRestaurantQuery : setMenuQuery}
          placeholder={
            screen === 'restaurants'
              ? t('ابحث عن مطعم', 'Search restaurants')
              : t('ابحث في المنيو', 'Search the menu')
          }
          placeholderTextColor="#718078"
          style={[styles.search, { textAlign }]}
          returnKeyType="search"
        />
      ) : null}
    </View>
  );

  const renderRestaurants = () => {
    const visibleRestaurants = restaurants.filter((item) =>
      item.name.toLowerCase().includes(restaurantQuery.trim().toLowerCase()),
    );
    return (
      <View>
        <View style={styles.hero}>
          <Text style={[styles.title, { textAlign }]}>{t('اختار مطعمك', 'Choose a restaurant')}</Text>
          <Text style={[styles.body, { textAlign }]}>
            {t('ابدأ باختيار المطعم. ستظهر الأقسام والوجبات بعد الاختيار.', 'Choose a restaurant first. Its sections and menu appear after selection.')}
          </Text>
        </View>
        <View style={[styles.sectionHeader, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
          <Text style={styles.sectionTitle}>{t('المطاعم المتاحة', 'Available restaurants')}</Text>
          <Pressable onPress={() => void loadRestaurants(true)} accessibilityRole="button">
            <Text style={styles.link}>{t('تحديث', 'Refresh')}</Text>
          </Pressable>
        </View>
        {loadingRestaurants ? (
          <LoadingBox label={t('جارٍ تحميل المطاعم...', 'Loading restaurants...')} />
        ) : restaurantError ? (
          <EmptyBox
            title={t('تعذر تحميل المطاعم', 'Could not load restaurants')}
            detail={restaurantError}
            action={t('إعادة المحاولة', 'Try again')}
            onPress={() => void loadRestaurants()}
          />
        ) : visibleRestaurants.length === 0 ? (
          <EmptyBox
            title={t('لا توجد مطاعم متاحة حالياً', 'No restaurants available')}
            detail={restaurantQuery ? t('جرّب عبارة بحث أخرى.', 'Try another search.') : ''}
          />
        ) : (
          <View style={styles.cardList}>
            {visibleRestaurants.map((item) => (
              <Pressable
                key={item.id}
                style={styles.restaurantCard}
                onPress={() => void selectRestaurant(item)}
              >
                {renderImage(productImage(item), '🍽', styles.restaurantImage)}
                <View style={styles.flex}>
                  <Text style={[styles.cardTitle, { textAlign }]}>{item.name}</Text>
                  <Text style={[styles.muted, { textAlign }]}>
                    {item.available
                      ? t('متاح لاستقبال الطلبات', 'Accepting orders')
                      : t('غير متاح حالياً', 'Not available')}
                  </Text>
                  <View style={[styles.metaRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
                    {item.rating !== undefined && item.rating !== null && item.rating !== '' ? (
                      <Badge text={`★ ${item.rating}`} />
                    ) : null}
                    {item.area ? <Badge text={String(item.area)} /> : null}
                    {item.distance !== undefined && item.distance !== null && item.distance !== '' ? (
                      <Badge text={`${item.distance} ${t('كم', 'km')}`} />
                    ) : null}
                  </View>
                </View>
                <Pressable
                  accessibilityRole="button"
                  accessibilityLabel={customer.favorites.includes(`r:${item.id}`) ? t('إزالة من المفضلة', 'Remove from favorites') : t('إضافة إلى المفضلة', 'Add to favorites')}
                  style={styles.favoriteButton}
                  onPress={(event) => {
                    event.stopPropagation();
                    toggleFavorite(`r:${item.id}`);
                  }}
                >
                  <Text style={styles.favoriteText}>
                    {customer.favorites.includes(`r:${item.id}`) ? '♥' : '♡'}
                  </Text>
                </Pressable>
              </Pressable>
            ))}
          </View>
        )}
      </View>
    );
  };

  const visibleProducts = useMemo(() => {
    const all = categories.flatMap((category) =>
      category.products.map((product) => ({ category: category.name, product })),
    );
    const categoryFiltered = activeCategory
      ? all.filter((item) => item.category === activeCategory)
      : all;
    const query = menuQuery.trim().toLowerCase();
    return query
      ? categoryFiltered.filter(
          (item) =>
            item.product.name.toLowerCase().includes(query) ||
            item.category.toLowerCase().includes(query),
        )
      : categoryFiltered;
  }, [activeCategory, categories, menuQuery]);

  const renderMenu = () => {
    if (!restaurant) return null;
    return (
      <View>
        <Pressable style={styles.backButton} onPress={() => setScreen('restaurants')}>
          <Text style={styles.backText}>{t('← المطاعم', '← Restaurants')}</Text>
        </Pressable>
        <View style={styles.restaurantHero}>
          {renderImage(productImage(restaurant), '🍽', styles.coverImage)}
          <Text style={[styles.title, { textAlign }]}>{restaurant.name}</Text>
          <Text style={[styles.body, { textAlign }]}>
            {restaurant.available
              ? t('متاح لاستقبال الطلبات', 'Accepting orders')
              : t('غير متاح حالياً', 'Not accepting orders')}
          </Text>
          <View style={[styles.metaRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
            {restaurant.rating !== undefined && restaurant.rating !== null && restaurant.rating !== '' ? (
              <Badge text={`★ ${restaurant.rating}`} />
            ) : null}
            {restaurant.area ? <Badge text={String(restaurant.area)} /> : null}
            {restaurant.distance !== undefined && restaurant.distance !== null && restaurant.distance !== '' ? (
              <Badge text={`${restaurant.distance} ${t('كم', 'km')}`} />
            ) : null}
            <Pressable onPress={() => toggleFavorite(`r:${restaurant.id}`)}>
              <Badge text={customer.favorites.includes(`r:${restaurant.id}`) ? '♥' : '♡'} />
            </Pressable>
          </View>
        </View>
        <View style={[styles.sectionHeader, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
          <Text style={styles.sectionTitle}>{t('الأقسام', 'Sections')}</Text>
          {categories.length > 0 ? <Text style={styles.muted}>{categories.length}</Text> : null}
        </View>
        {loadingMenu ? (
          <LoadingBox label={t('جارٍ تحميل المنيو...', 'Loading menu...')} />
        ) : menuError ? (
          <EmptyBox
            title={t('تعذر تحميل المنيو', 'Could not load the menu')}
            detail={menuError}
            action={t('إعادة المحاولة', 'Try again')}
            onPress={() => void selectRestaurant(restaurant)}
          />
        ) : categories.length === 0 ? (
          <EmptyBox title={t('لا توجد أقسام في المنيو.', 'No menu sections are available.')} />
        ) : (
          <>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.categoryList}>
              {categories.map((item) => (
                <Pressable
                  key={item.name}
                  onPress={() => setActiveCategory(item.name)}
                  style={[
                    styles.categoryChip,
                    activeCategory === item.name && styles.categoryChipActive,
                  ]}
                >
                  <Text style={[
                    styles.categoryText,
                    activeCategory === item.name && styles.categoryTextActive,
                  ]}>{item.name}</Text>
                </Pressable>
              ))}
            </ScrollView>
            <Text style={[styles.sectionTitle, styles.menuHeading, { textAlign }]}>
              {activeCategory || t('الوجبات', 'Meals')}
            </Text>
            {visibleProducts.length === 0 ? (
              <EmptyBox title={t('لا توجد وجبات في هذا القسم.', 'No meals in this section.')} />
            ) : (
              <View style={styles.cardList}>
                {visibleProducts.map(({ category, product }) => {
                  const favoriteKey = productFavoriteKey(product, restaurant.id);
                  return (
                    <View key={`${category}:${product.name}`} style={styles.productCard}>
                      <Pressable
                        style={styles.productMain}
                        onPress={() => {
                          setActiveCategory(category);
                          setSelectedProduct(product);
                          setScreen('product');
                        }}
                      >
                        {renderImage(productImage(product), '🍴', styles.productImage)}
                        <View style={styles.flex}>
                          <Text style={[styles.cardTitle, { textAlign }]}>{product.name}</Text>
                          <Text style={[styles.price, { textAlign }]}>{money(product.price, language)}</Text>
                          {product.description ? (
                            <Text style={[styles.muted, { textAlign }]} numberOfLines={2}>{product.description}</Text>
                          ) : null}
                          {product.available === false ? (
                            <Text style={[styles.unavailable, { textAlign }]}>{t('غير متاح', 'Unavailable')}</Text>
                          ) : null}
                        </View>
                      </Pressable>
                      <View style={[styles.cardActions, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
                        <Pressable onPress={() => toggleFavorite(favoriteKey)} style={styles.iconAction}>
                          <Text style={styles.favoriteText}>{customer.favorites.includes(favoriteKey) ? '♥' : '♡'}</Text>
                        </Pressable>
                        <Pressable
                          disabled={!product.available || !restaurant.available}
                          onPress={() => addToCart(product)}
                          style={[styles.primaryButton, styles.flex, (!product.available || !restaurant.available) && styles.disabled]}
                        >
                          <Text style={styles.primaryButtonText}>{t('أضف للسلة', 'Add to cart')}</Text>
                        </Pressable>
                      </View>
                    </View>
                  );
                })}
              </View>
            )}
          </>
        )}
      </View>
    );
  };

  const renderProduct = () => {
    if (!selectedProduct || !restaurant) return null;
    const key = productFavoriteKey(selectedProduct, restaurant.id);
    const image = productImage(selectedProduct);
    return (
      <View>
        <Pressable style={styles.backButton} onPress={() => setScreen('restaurant')}>
          <Text style={styles.backText}>{t('← المنيو', '← Menu')}</Text>
        </Pressable>
        {renderImage(image, '🍴', styles.detailImage)}
        <View style={styles.card}>
          <Text style={[styles.title, { textAlign }]}>{selectedProduct.name}</Text>
          <Text style={[styles.price, styles.detailPrice, { textAlign }]}>{money(selectedProduct.price, language)}</Text>
          {selectedProduct.description ? (
            <Text style={[styles.body, { textAlign }]}>{selectedProduct.description}</Text>
          ) : null}
          {Array.isArray(selectedProduct.addons) && selectedProduct.addons.length > 0 ? (
            <View style={styles.addonBox}>
              <Text style={[styles.sectionTitle, { textAlign }]}>{t('الإضافات المتاحة', 'Available add-ons')}</Text>
              {selectedProduct.addons.map((addon) => (
                <Text key={addon.name} style={[styles.body, { textAlign }]}>
                  {addon.name}{addon.price ? ` · ${money(addon.price, language)}` : ''}
                </Text>
              ))}
            </View>
          ) : null}
          <View style={[styles.cardActions, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
            <Pressable style={styles.iconAction} onPress={() => toggleFavorite(key)}>
              <Text style={styles.favoriteText}>{customer.favorites.includes(key) ? '♥' : '♡'}</Text>
            </Pressable>
            <Pressable
              disabled={!selectedProduct.available || !restaurant.available}
              style={[styles.primaryButton, styles.flex, (!selectedProduct.available || !restaurant.available) && styles.disabled]}
              onPress={() => addToCart(selectedProduct)}
            >
              <Text style={styles.primaryButtonText}>{t('أضف للسلة', 'Add to cart')}</Text>
            </Pressable>
          </View>
        </View>
      </View>
    );
  };

  const renderCart = () => (
    <View>
      <Text style={[styles.title, { textAlign }]}>{t('السلة', 'Cart')}</Text>
      {customer.cart.length === 0 ? (
        <EmptyBox
          title={t('السلة فارغة', 'Your cart is empty')}
          detail={t('اختر مطعماً وأضف وجبات للمتابعة.', 'Choose a restaurant and add menu items to continue.')}
          action={t('اختيار مطعم', 'Choose a restaurant')}
          onPress={() => setScreen('restaurants')}
        />
      ) : (
        <>
          <View style={styles.card}>
            {customer.cart.map((item) => (
              <View key={`${item.restaurantId}:${item.category}:${item.name}`} style={styles.cartRow}>
                <View style={styles.flex}>
                  <Text style={[styles.cardTitle, { textAlign }]}>{item.name}</Text>
                  <Text style={[styles.muted, { textAlign }]}>{item.category} · {money(item.price, language)}</Text>
                </View>
                <View style={styles.quantityControl}>
                  <Pressable style={styles.qtyButton} onPress={() => changeQuantity(item, -1)}>
                    <Text style={styles.qtyButtonText}>−</Text>
                  </Pressable>
                  <Text style={styles.quantityText}>{item.quantity}</Text>
                  <Pressable style={styles.qtyButton} onPress={() => changeQuantity(item, 1)}>
                    <Text style={styles.qtyButtonText}>+</Text>
                  </Pressable>
                </View>
                <Pressable
                  accessibilityRole="button"
                  onPress={() => changeQuantity(item, -item.quantity)}
                  style={styles.deleteButton}
                >
                  <Text style={styles.deleteText}>{t('حذف', 'Remove')}</Text>
                </Pressable>
              </View>
            ))}
            <View style={[styles.totalRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
              <Text style={styles.sectionTitle}>{t('المجموع', 'Subtotal')}</Text>
              <Text style={styles.price}>{money(cartTotal, language)}</Text>
            </View>
          </View>
          <Pressable style={styles.primaryButton} onPress={() => setScreen('checkout')}>
            <Text style={styles.primaryButtonText}>{t('متابعة إلى إتمام الطلب', 'Continue to checkout')}</Text>
          </Pressable>
          <Pressable style={styles.secondaryButton} onPress={() => setScreen('restaurant')}>
            <Text style={styles.secondaryButtonText}>{t('العودة للمنيو', 'Back to menu')}</Text>
          </Pressable>
        </>
      )}
    </View>
  );

  const renderCheckout = () => (
    <View>
      <Pressable style={styles.backButton} onPress={() => setScreen('cart')}>
        <Text style={styles.backText}>{t('← السلة', '← Cart')}</Text>
      </Pressable>
      <Text style={[styles.title, { textAlign }]}>{t('بيانات الطلب', 'Order details')}</Text>
      <View style={styles.card}>
        <Text style={[styles.sectionTitle, { textAlign }]}>{t('مراجعة السلة', 'Review your cart')}</Text>
        {customer.cart.map((item) => (
          <View
            key={`${item.restaurantId}:${item.category}:${item.name}`}
            style={[styles.totalRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}
          >
            <Text style={[styles.body, styles.flex, { textAlign }]}>
              {item.name} × {item.quantity}
            </Text>
            <Text style={styles.muted}>{money(item.price * item.quantity, language)}</Text>
          </View>
        ))}
        <View style={[styles.totalRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
          <Text style={styles.body}>{t('المطعم', 'Restaurant')}</Text>
          <Text style={styles.sectionTitle}>
            {restaurant?.name || customer.cart[0]?.restaurantName}
          </Text>
        </View>
        <Field
          label={t('الاسم', 'Name')}
          value={customer.profile.name}
          onChangeText={(value) => updateProfileField('name', value)}
          placeholder={t('اكتب اسمك', 'Your name')}
          textAlign={textAlign}
          autoCapitalize="words"
        />
        <Field
          label={t('رقم الهاتف', 'Phone number')}
          value={customer.profile.phone}
          onChangeText={(value) => updateProfileField('phone', value)}
          placeholder="07xxxxxxxxx"
          textAlign="left"
          keyboardType="phone-pad"
        />
        <Text style={[styles.fieldLabel, { textAlign }]}>{t('طريقة الاستلام', 'Fulfillment')}</Text>
        <View style={[styles.choiceRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
          <ChoiceButton
            active={deliveryMethod === 'delivery'}
            label={t('توصيل', 'Delivery')}
            onPress={() => setDeliveryMethod('delivery')}
          />
          <ChoiceButton
            active={deliveryMethod === 'pickup'}
            label={t('استلام من المطعم', 'Restaurant pickup')}
            onPress={() => setDeliveryMethod('pickup')}
          />
        </View>
        {deliveryMethod === 'delivery' ? (
          <>
            <Text style={[styles.fieldLabel, { textAlign }]}>{t('موقع التوصيل', 'Delivery location')}</Text>
            <Pressable
              disabled={locationBusy}
              style={styles.secondaryButton}
              onPress={() => void chooseCurrentLocation()}
            >
              {locationBusy ? (
                <ActivityIndicator color={brand.green2} />
              ) : (
                <Text style={styles.secondaryButtonText}>{t('تحديد موقعي الحالي', 'Use my current location')}</Text>
              )}
            </Pressable>
            {locationPoint ? (
              <Text style={[styles.muted, { textAlign }]}>
                {t('تم تحديد الموقع', 'Location selected')}: {locationPoint.lat}, {locationPoint.lon}
              </Text>
            ) : (
              <Text style={[styles.muted, { textAlign }]}>{t('الموقع مطلوب للتوصيل.', 'Location is required for delivery.')}</Text>
            )}
            <Field
              label={t('العنوان', 'Address')}
              value={customer.profile.address}
              onChangeText={(value) => updateProfileField('address', value)}
              placeholder={t('العنوان أو وصف المكان', 'Address or directions')}
              textAlign={textAlign}
            />
          </>
        ) : null}
        <Text style={[styles.fieldLabel, { textAlign }]}>{t('ملاحظات للطلب', 'Order notes')}</Text>
        <TextInput
          value={customer.profile.notes}
          onChangeText={(value) => updateProfileField('notes', value)}
          placeholder={t('ملاحظات اختيارية', 'Optional notes')}
          placeholderTextColor={brand.muted}
          style={[styles.input, styles.notesInput, { textAlign }]}
          maxLength={1000}
          multiline
          textAlignVertical="top"
        />
        <Text style={[styles.fieldLabel, { textAlign }]}>{t('الدفع', 'Payment')}</Text>
        <View style={styles.readOnlyField}>
          <Text style={[styles.body, { textAlign }]}>{t('نقداً عند الاستلام', 'Cash on delivery / pickup')}</Text>
        </View>
        <Pressable
          style={[styles.consentRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}
          onPress={() => setConsent((value) => !value)}
        >
          <View style={[styles.checkbox, consent && styles.checkboxActive]}>
            <Text style={styles.checkboxMark}>{consent ? '✓' : ''}</Text>
          </View>
          <Text style={[styles.body, styles.flex, { textAlign }]}>
            {t('أوافق على إرسال بيانات الطلب للمطعم لمعالجته.', 'I consent to sending my order details to the restaurant for processing.')}
          </Text>
        </Pressable>
        <View style={[styles.totalRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
          <Text style={styles.sectionTitle}>{t('الإجمالي الحالي', 'Current total')}</Text>
          <Text style={styles.price}>{money(cartTotal, language)}</Text>
        </View>
        {submitMessage ? <Text style={[styles.errorText, { textAlign }]}>{submitMessage}</Text> : null}
        <Pressable
          disabled={submitting}
          style={[styles.primaryButton, submitting && styles.disabled]}
          onPress={() => void submitOrder()}
        >
          {submitting ? (
            <ActivityIndicator color="#ffffff" />
          ) : (
            <Text style={styles.primaryButtonText}>{t('إرسال الطلب', 'Submit order')}</Text>
          )}
        </Pressable>
      </View>
    </View>
  );

  const renderConfirmation = () => (
    <View style={styles.confirmation}>
      <Text style={styles.confirmIcon}>✓</Text>
      <Text style={[styles.title, { textAlign: 'center' }]}>{t('تم استلام طلبك', 'Order received')}</Text>
      <Text style={[styles.body, { textAlign: 'center' }]}>
        {acceptedOrder
          ? `${t('رقم الطلب', 'Order number')} #${acceptedOrder.id}`
          : t('يمكنك متابعة حالة الطلب من صفحة الطلبات.', 'Track your order from order history.')}
      </Text>
      {acceptedOrder ? (
        <Text style={[styles.sectionTitle, { marginVertical: 12 }]}>{money(acceptedOrder.total, language)}</Text>
      ) : null}
      <Pressable style={styles.primaryButton} onPress={() => openTracking(trackingToken)}>
        <Text style={styles.primaryButtonText}>{t('تتبع الطلب', 'Track order')}</Text>
      </Pressable>
      <Pressable style={styles.secondaryButton} onPress={() => setScreen('orders')}>
        <Text style={styles.secondaryButtonText}>{t('طلباتي', 'Order history')}</Text>
      </Pressable>
      <Pressable style={styles.secondaryButton} onPress={() => setScreen('restaurants')}>
        <Text style={styles.secondaryButtonText}>{t('اختيار مطعم آخر', 'Choose another restaurant')}</Text>
      </Pressable>
    </View>
  );

  const renderTracking = () => {
    if (!trackingToken) {
      return <EmptyBox title={t('لا يوجد طلب للتتبع.', 'No order is selected for tracking.')} />;
    }
    if (trackingError && !tracking) {
      return (
        <EmptyBox
          title={t('تعذر تحميل حالة الطلب', 'Could not load order status')}
          detail={trackingError}
          action={t('إعادة المحاولة', 'Try again')}
          onPress={() => void refreshTracking()}
        />
      );
    }
    if (!tracking) return <LoadingBox label={t('جارٍ تحميل حالة الطلب...', 'Loading order status...')} />;
    const currentStatus = tracking.status;
    const knownStatuses = ['new', 'preparing', 'ready', 'completed'];
    const currentIndex = knownStatuses.indexOf(currentStatus);
    return (
      <View>
        <Pressable style={styles.backButton} onPress={() => setScreen('orders')}>
          <Text style={styles.backText}>{t('← طلباتي', '← Order history')}</Text>
        </Pressable>
        <View style={styles.card}>
          <Text style={[styles.title, { textAlign }]}>{t('تتبع الطلب', 'Track order')} #{tracking.order_id}</Text>
          <Text style={[styles.muted, { textAlign }]}>{tracking.restaurant_name}</Text>
          {currentStatus === 'cancelled' ? (
            <View style={styles.cancelBanner}>
              <Text style={[styles.errorText, { textAlign }]}>{statusText(currentStatus, language)}</Text>
            </View>
          ) : (
            <View style={styles.statusList}>
              {knownStatuses.map((status, index) => (
                <View key={status} style={[styles.statusRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
                  <View style={[styles.statusDot, index <= currentIndex && styles.statusDotActive]} />
                  <Text style={[styles.body, index === currentIndex && styles.statusCurrent, { textAlign }]}>
                    {statusText(status, language)}
                  </Text>
                </View>
              ))}
            </View>
          )}
          <View style={[styles.totalRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
            <Text style={styles.body}>{t('الحالة الحالية', 'Current status')}</Text>
            <Text style={styles.sectionTitle}>{statusText(currentStatus, language)}</Text>
          </View>
          <View style={[styles.totalRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
            <Text style={styles.body}>{t('الإجمالي', 'Total')}</Text>
            <Text style={styles.price}>{money(tracking.total, language)}</Text>
          </View>
          {tracking.items.map((item, index) => (
            <Text key={`${item.name}:${index}`} style={[styles.muted, { textAlign }]}>
              {item.name} × {item.qty}
            </Text>
          ))}
          {trackingError ? <Text style={[styles.errorText, { textAlign }]}>{trackingError}</Text> : null}
          <Pressable style={styles.secondaryButton} onPress={() => void refreshTracking()}>
            <Text style={styles.secondaryButtonText}>{t('تحديث الحالة', 'Refresh status')}</Text>
          </Pressable>
        </View>
      </View>
    );
  };

  const renderOrders = () => (
    <View>
      <Text style={[styles.title, { textAlign }]}>{t('طلباتي على هذا الجهاز', 'Orders on this device')}</Text>
      <Text style={[styles.muted, { textAlign, marginBottom: 12 }]}>
        {t('السجل محفوظ محلياً على هذا الجهاز.', 'History is stored locally on this device.')}
      </Text>
      {customer.orders.length === 0 ? (
        <EmptyBox
          title={t('لا توجد طلبات محفوظة.', 'No saved orders yet.')}
          action={t('اختيار مطعم', 'Choose a restaurant')}
          onPress={() => setScreen('restaurants')}
        />
      ) : (
        customer.orders.map((order) => (
          <View key={order.submissionId} style={[styles.card, styles.orderCard]}>
            <View style={[styles.totalRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
              <View style={styles.flex}>
                <Text style={[styles.cardTitle, { textAlign }]}>{t('طلب', 'Order')} #{order.id}</Text>
                <Text style={[styles.muted, { textAlign }]}>{order.restaurantName}</Text>
              </View>
              <Badge text={statusText(order.status, language)} />
            </View>
            <Text style={[styles.muted, { textAlign, marginTop: 8 }]}>
              {order.items.map((item) => `${item.name} × ${item.quantity}`).join(' · ')}
            </Text>
            <View style={[styles.totalRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
              <Text style={styles.body}>{t('الإجمالي', 'Total')}</Text>
              <Text style={styles.price}>{money(order.total, language)}</Text>
            </View>
            <View style={[styles.cardActions, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
              <Pressable style={[styles.secondaryButton, styles.flex]} onPress={() => openTracking(order.trackingToken)}>
                <Text style={styles.secondaryButtonText}>{t('تتبع', 'Track')}</Text>
              </Pressable>
              <Pressable style={[styles.primaryButton, styles.flex]} onPress={() => void reorder(order)}>
                <Text style={styles.primaryButtonText}>{t('إعادة الطلب', 'Reorder')}</Text>
              </Pressable>
            </View>
          </View>
        ))
      )}
    </View>
  );

  const renderFavorites = () => {
    const restaurantIds = customer.favorites
      .filter((item) => item.startsWith('r:'))
      .map((item) => item.slice(2));
    const favoriteRestaurants = restaurants.filter((item) => restaurantIds.includes(item.id));
    return (
      <View>
        <Text style={[styles.title, { textAlign }]}>{t('المفضلة', 'Favorites')}</Text>
        {favoriteRestaurants.length === 0 && favoriteMeals.length === 0 && !loadingFavoriteMeals ? (
          <EmptyBox title={t('لا توجد عناصر في المفضلة.', 'No favorites yet.')} />
        ) : (
          <>
            {favoriteRestaurants.map((item) => (
              <Pressable key={item.id} style={styles.restaurantCard} onPress={() => void selectRestaurant(item)}>
                <Text style={styles.favoriteText}>♥</Text>
                <View style={styles.flex}>
                  <Text style={[styles.cardTitle, { textAlign }]}>{item.name}</Text>
                  <Text style={[styles.muted, { textAlign }]}>{t('مطعم', 'Restaurant')}</Text>
                </View>
              </Pressable>
            ))}
            {loadingFavoriteMeals ? (
              <LoadingBox label={t('جارٍ تحميل الوجبات المفضلة...', 'Loading favorite meals...')} />
            ) : null}
            {favoriteMeals.map(({ restaurant: itemRestaurant, category, product }) => (
              <View key={`${itemRestaurant.id}:${category}:${product.name}`} style={styles.restaurantCard}>
                <View style={styles.flex}>
                  <Text style={[styles.cardTitle, { textAlign }]}>{product.name}</Text>
                  <Text style={[styles.muted, { textAlign }]}>
                    {itemRestaurant.name} · {category}
                  </Text>
                  <Text style={[styles.price, { textAlign }]}>{money(product.price, language)}</Text>
                </View>
                <Pressable
                  onPress={() => void selectRestaurant(itemRestaurant)}
                  style={styles.secondaryButton}
                >
                  <Text style={styles.secondaryButtonText}>{t('عرض المنيو', 'View menu')}</Text>
                </Pressable>
              </View>
            ))}
          </>
        )}
      </View>
    );
  };

  const renderAccount = () => (
    <View>
      <Text style={[styles.title, { textAlign }]}>{t('الحساب والإعدادات', 'Account and settings')}</Text>
      <View style={styles.card}>
        <Text style={[styles.fieldLabel, { textAlign }]}>{t('اللغة', 'Language')}</Text>
        <View style={[styles.choiceRow, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
          <ChoiceButton active={language === 'ar'} label="العربية" onPress={() => changeLanguage('ar')} />
          <ChoiceButton active={language === 'en'} label="English" onPress={() => changeLanguage('en')} />
        </View>
        <Field
          label={t('الاسم', 'Name')}
          value={customer.profile.name}
          onChangeText={(value) => updateProfileField('name', value)}
          placeholder={t('اسم العميل', 'Customer name')}
          textAlign={textAlign}
        />
        <Field
          label={t('رقم الهاتف', 'Phone number')}
          value={customer.profile.phone}
          onChangeText={(value) => updateProfileField('phone', value)}
          placeholder="07xxxxxxxxx"
          textAlign="left"
          keyboardType="phone-pad"
        />
        <Text style={[styles.fieldLabel, { textAlign }]}>{t('عنوان خادم FoodoralQ', 'FoodoralQ server URL')}</Text>
        <TextInput
          autoCapitalize="none"
          autoCorrect={false}
          keyboardType="url"
          value={apiUrlDraft}
          onChangeText={setApiUrlDraft}
          placeholder="https://your-server.example"
          placeholderTextColor={brand.muted}
          style={[styles.input, { textAlign: 'left' }]}
        />
        <Text style={[styles.muted, { textAlign, marginTop: 5 }]}>
          {t('يُستخدم عنوان الخادم نفسه للمطاعم والمنيو والطلبات والتتبع.', 'This server URL is used for restaurants, menus, orders, and tracking.')}
        </Text>
        <Pressable style={styles.primaryButton} onPress={saveApiUrl}>
          <Text style={styles.primaryButtonText}>{t('حفظ عنوان الخادم', 'Save server URL')}</Text>
        </Pressable>
        <Pressable style={styles.secondaryButton} onPress={() => setScreen('orders')}>
          <Text style={styles.secondaryButtonText}>{t('عرض سجل الطلبات', 'View order history')}</Text>
        </Pressable>
        <Text style={[styles.muted, { textAlign, marginTop: 12 }]}>
          {t('بيانات الحساب والمفضلة والسجل محفوظة محلياً. تسجيل الدخول المتزامن غير متاح في API الحالي.', 'Profile, favorites, and history are stored locally. The current API does not provide synchronized customer sign-in.')}
        </Text>
      </View>
    </View>
  );

  const favoriteMealSignature = JSON.stringify(
    customer.favorites.filter((item) => item.startsWith('p:')),
  );

  useEffect(() => {
    if (screen !== 'favorites') return;
    const favoriteKeys = JSON.parse(favoriteMealSignature) as string[];
    if (!favoriteKeys.length || !restaurants.length) {
      setFavoriteMeals([]);
      setLoadingFavoriteMeals(false);
      return;
    }

    let active = true;
    setLoadingFavoriteMeals(true);
    const favoriteParts = favoriteKeys.flatMap((key) => {
      const divider = key.indexOf(':', 2);
      if (divider < 0) return [];
      return [{ restaurantId: key.slice(2, divider), name: key.slice(divider + 1) }];
    });
    const restaurantIds = [...new Set(favoriteParts.map((item) => item.restaurantId))];

    void Promise.all(
      restaurantIds.map(async (restaurantId) => {
        const knownRestaurant = restaurants.find((item) => item.id === restaurantId);
        if (!knownRestaurant) return [];
        try {
          const result = await apiRequest<{ categories?: MenuCategory[] }>(
            customer.apiBaseUrl,
            `/api/restaurants/${encodeURIComponent(restaurantId)}/menu`,
          );
          return (result.categories || []).flatMap((category) =>
            category.products
              .filter((product) =>
                favoriteParts.some(
                  (favorite) =>
                    favorite.restaurantId === restaurantId &&
                    favorite.name === product.name,
                ),
              )
              .map((product) => ({
                restaurant: knownRestaurant,
                category: category.name,
                product,
              })),
          );
        } catch {
          return [];
        }
      }),
    )
      .then((groups) => {
        if (active) setFavoriteMeals(groups.flat());
      })
      .finally(() => {
        if (active) setLoadingFavoriteMeals(false);
      });
    return () => {
      active = false;
    };
  }, [customer.apiBaseUrl, favoriteMealSignature, restaurants, screen]);

  const renderScreen = () => {
    switch (screen) {
      case 'restaurants':
        return renderRestaurants();
      case 'restaurant':
        return renderMenu();
      case 'product':
        return renderProduct();
      case 'cart':
        return renderCart();
      case 'checkout':
        return renderCheckout();
      case 'confirmation':
        return renderConfirmation();
      case 'tracking':
        return renderTracking();
      case 'orders':
        return renderOrders();
      case 'favorites':
        return renderFavorites();
      case 'account':
        return renderAccount();
      default:
        return renderRestaurants();
    }
  };

  if (!ready) {
    return (
      <SafeAreaView style={styles.loadingScreen}>
        <ActivityIndicator size="large" color={brand.green2} />
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.safeArea}>
      {renderHeader()}
      <KeyboardAvoidingView
        style={styles.flex}
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      >
        <ScrollView
          style={styles.flex}
          contentContainerStyle={[styles.content, { direction: rtl ? 'rtl' : 'ltr' }]}
          keyboardShouldPersistTaps="handled"
          refreshControl={
            screen === 'restaurants'
              ? <RefreshControl refreshing={refreshing} onRefresh={() => void loadRestaurants(true)} tintColor={brand.green2} />
              : undefined
          }
        >
          {renderScreen()}
        </ScrollView>
      </KeyboardAvoidingView>
      {screen !== 'restaurants' && screen !== 'product' && screen !== 'checkout' && screen !== 'confirmation' && screen !== 'tracking' ? (
        <View style={[styles.bottomBar, { flexDirection: rtl ? 'row-reverse' : 'row' }]}>
          <NavButton label={t('المطاعم', 'Restaurants')} icon="🏪" active={screen === 'restaurant'} onPress={() => setScreen(restaurant ? 'restaurant' : 'restaurants')} />
          <NavButton label={t('السلة', 'Cart')} icon="🛒" badge={customer.cart.length || undefined} active={screen === 'cart'} onPress={() => setScreen('cart')} />
          <NavButton label={t('طلباتي', 'Orders')} icon="📦" active={screen === 'orders'} onPress={() => setScreen('orders')} />
          <NavButton label={t('المفضلة', 'Favorites')} icon="♥" active={screen === 'favorites'} onPress={() => setScreen('favorites')} />
          <NavButton label={t('حسابي', 'Account')} icon="👤" active={screen === 'account'} onPress={() => setScreen('account')} />
        </View>
      ) : null}
      {toast ? (
        <View style={styles.toast} pointerEvents="none">
          <Text style={styles.toastText}>{toast}</Text>
        </View>
      ) : null}
    </SafeAreaView>
  );
}

function LoadingBox({ label }: { label: string }) {
  return (
    <View style={styles.emptyBox}>
      <ActivityIndicator color={brand.green2} />
      <Text style={[styles.muted, { marginTop: 10 }]}>{label}</Text>
    </View>
  );
}

function EmptyBox({
  title,
  detail,
  action,
  onPress,
}: {
  title: string;
  detail?: string;
  action?: string;
  onPress?: () => void;
}) {
  return (
    <View style={styles.emptyBox}>
      <Text style={styles.cardTitle}>{title}</Text>
      {detail ? <Text style={[styles.muted, { textAlign: 'center', marginTop: 7 }]}>{detail}</Text> : null}
      {action && onPress ? (
        <Pressable style={styles.primaryButton} onPress={onPress}>
          <Text style={styles.primaryButtonText}>{action}</Text>
        </Pressable>
      ) : null}
    </View>
  );
}

function Badge({ text }: { text: string }) {
  return (
    <View style={styles.badge}>
      <Text style={styles.badgeText}>{text}</Text>
    </View>
  );
}

function Field({
  label,
  value,
  onChangeText,
  placeholder,
  textAlign,
  keyboardType,
  autoCapitalize,
}: {
  label: string;
  value: string;
  onChangeText: (value: string) => void;
  placeholder?: string;
  textAlign: 'left' | 'right';
  keyboardType?: 'default' | 'phone-pad' | 'email-address' | 'url';
  autoCapitalize?: 'none' | 'sentences' | 'words' | 'characters';
}) {
  return (
    <>
      <Text style={[styles.fieldLabel, { textAlign }]}>{label}</Text>
      <TextInput
        value={value}
        onChangeText={onChangeText}
        placeholder={placeholder}
        placeholderTextColor={brand.muted}
        keyboardType={keyboardType || 'default'}
        autoCapitalize={autoCapitalize || 'sentences'}
        style={[styles.input, { textAlign }]}
        maxLength={keyboardType === 'phone-pad' ? 32 : 120}
      />
    </>
  );
}

function ChoiceButton({
  active,
  label,
  onPress,
}: {
  active: boolean;
  label: string;
  onPress: () => void;
}) {
  return (
    <Pressable
      onPress={onPress}
      style={[styles.choiceButton, active && styles.choiceButtonActive]}
    >
      <Text style={[styles.choiceText, active && styles.choiceTextActive]}>{label}</Text>
    </Pressable>
  );
}

function NavButton({
  label,
  icon,
  active,
  badge,
  onPress,
}: {
  label: string;
  icon: string;
  active: boolean;
  badge?: number;
  onPress: () => void;
}) {
  return (
    <Pressable style={styles.navButton} onPress={onPress}>
      <View>
        <Text style={[styles.navIcon, active && styles.navActive]}>{icon}</Text>
        {badge ? <View style={styles.navBadge}><Text style={styles.navBadgeText}>{badge}</Text></View> : null}
      </View>
      <Text style={[styles.navLabel, active && styles.navActive]} numberOfLines={1}>{label}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  safeArea: { flex: 1, backgroundColor: brand.background },
  loadingScreen: { flex: 1, alignItems: 'center', justifyContent: 'center', backgroundColor: brand.background },
  flex: { flex: 1 },
  header: {
    backgroundColor: brand.green,
    paddingHorizontal: 16,
    paddingTop: 8,
    paddingBottom: 14,
    borderBottomLeftRadius: 24,
    borderBottomRightRadius: 24,
  },
  headerTop: { alignItems: 'center', justifyContent: 'space-between' },
  brandText: { color: '#ffffff', fontSize: 25, fontWeight: '900', letterSpacing: -0.6 },
  brandQ: { color: brand.gold },
  languageButton: {
    minHeight: 40,
    justifyContent: 'center',
    paddingHorizontal: 12,
    borderRadius: 13,
    backgroundColor: 'rgba(255,255,255,0.13)',
  },
  languageButtonText: { color: '#ffffff', fontSize: 13, fontWeight: '800' },
  search: {
    marginTop: 13,
    backgroundColor: '#ffffff',
    borderRadius: 14,
    paddingHorizontal: 14,
    paddingVertical: 12,
    minHeight: 46,
    color: brand.ink,
    fontSize: 15,
  },
  content: { padding: 16, paddingBottom: 28, gap: 12 },
  hero: { backgroundColor: '#e7f1ec', padding: 18, borderRadius: 22, marginBottom: 8 },
  title: { fontSize: 22, fontWeight: '900', color: brand.ink, marginBottom: 6 },
  body: { fontSize: 14, lineHeight: 21, color: brand.ink },
  muted: { fontSize: 12, lineHeight: 18, color: brand.muted },
  sectionHeader: { marginTop: 10, marginBottom: 3, alignItems: 'center', justifyContent: 'space-between' },
  sectionTitle: { color: brand.ink, fontWeight: '800', fontSize: 16 },
  link: { color: brand.green2, fontWeight: '800', padding: 6 },
  cardList: { gap: 11 },
  restaurantCard: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 11,
    backgroundColor: brand.card,
    borderRadius: 18,
    padding: 12,
    borderWidth: 1,
    borderColor: brand.line,
    minHeight: 100,
  },
  restaurantImage: { width: 75, height: 75, borderRadius: 14 },
  imageFallback: { backgroundColor: '#dcebe4', alignItems: 'center', justifyContent: 'center' },
  imageFallbackText: { fontSize: 30, color: brand.green2 },
  cardTitle: { color: brand.ink, fontSize: 16, fontWeight: '800' },
  metaRow: { gap: 6, flexWrap: 'wrap', marginTop: 7, alignItems: 'center' },
  badge: { backgroundColor: '#f0f4f1', paddingHorizontal: 9, paddingVertical: 5, borderRadius: 999 },
  badgeText: { color: '#51635a', fontWeight: '700', fontSize: 11 },
  favoriteButton: { paddingHorizontal: 8, paddingVertical: 6 },
  favoriteText: { color: '#c0392b', fontSize: 21, fontWeight: '800' },
  backButton: { alignSelf: 'flex-start', borderWidth: 1, borderColor: brand.line, backgroundColor: '#fff', borderRadius: 12, paddingHorizontal: 12, paddingVertical: 9, marginBottom: 12 },
  backText: { color: brand.green2, fontWeight: '800' },
  restaurantHero: { backgroundColor: '#ffffff', borderRadius: 20, padding: 13, borderWidth: 1, borderColor: brand.line },
  coverImage: { width: '100%', height: 145, borderRadius: 16, marginBottom: 12 },
  categoryList: { gap: 8, paddingVertical: 6 },
  categoryChip: { borderColor: brand.line, borderWidth: 1, backgroundColor: '#fff', paddingHorizontal: 14, paddingVertical: 9, borderRadius: 999 },
  categoryChipActive: { backgroundColor: brand.green2, borderColor: brand.green2 },
  categoryText: { color: brand.ink, fontWeight: '700' },
  categoryTextActive: { color: '#fff' },
  menuHeading: { marginTop: 8, marginBottom: 4 },
  productCard: { backgroundColor: '#fff', borderWidth: 1, borderColor: brand.line, borderRadius: 18, padding: 12 },
  productMain: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  productImage: { width: 88, height: 82, borderRadius: 14 },
  price: { color: brand.green2, fontSize: 15, fontWeight: '900', marginTop: 4 },
  unavailable: { color: brand.danger, fontSize: 12, fontWeight: '700', marginTop: 4 },
  cardActions: { gap: 8, alignItems: 'center', marginTop: 10 },
  primaryButton: { minHeight: 46, borderRadius: 13, backgroundColor: brand.green2, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 14, paddingVertical: 11, marginTop: 10 },
  primaryButtonText: { color: '#ffffff', fontSize: 14, fontWeight: '900', textAlign: 'center' },
  secondaryButton: { minHeight: 44, borderRadius: 13, borderWidth: 1, borderColor: brand.line, backgroundColor: '#ffffff', alignItems: 'center', justifyContent: 'center', paddingHorizontal: 12, paddingVertical: 10, marginTop: 9 },
  secondaryButtonText: { color: brand.green2, fontSize: 14, fontWeight: '800', textAlign: 'center' },
  iconAction: { width: 44, height: 44, alignItems: 'center', justifyContent: 'center', borderRadius: 12, borderWidth: 1, borderColor: brand.line },
  disabled: { opacity: 0.55 },
  detailImage: { width: '100%', height: 220, borderRadius: 20, marginBottom: 12 },
  notesInput: { minHeight: 90, paddingTop: 12 },
  detailPrice: { fontSize: 20, marginBottom: 12 },
  card: { backgroundColor: '#ffffff', borderRadius: 18, borderWidth: 1, borderColor: brand.line, padding: 14, marginBottom: 10 },
  addonBox: { marginTop: 12, paddingTop: 12, borderTopWidth: 1, borderTopColor: brand.line },
  cartRow: { flexDirection: 'row', gap: 9, alignItems: 'center', borderBottomWidth: 1, borderBottomColor: brand.line, paddingVertical: 12 },
  quantityControl: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  qtyButton: { width: 32, height: 32, borderRadius: 9, borderWidth: 1, borderColor: brand.line, alignItems: 'center', justifyContent: 'center' },
  qtyButtonText: { color: brand.green2, fontSize: 20, fontWeight: '800' },
  quantityText: { minWidth: 18, color: brand.ink, fontWeight: '800', textAlign: 'center' },
  deleteButton: { paddingHorizontal: 4, paddingVertical: 6 },
  deleteText: { color: brand.danger, fontWeight: '700', fontSize: 12 },
  totalRow: { alignItems: 'center', justifyContent: 'space-between', gap: 8, marginTop: 10 },
  emptyBox: { alignItems: 'center', justifyContent: 'center', backgroundColor: '#ffffff', borderRadius: 18, borderWidth: 1, borderStyle: 'dashed', borderColor: brand.line, padding: 25, minHeight: 110 },
  fieldLabel: { color: brand.ink, fontSize: 13, fontWeight: '800', marginTop: 12, marginBottom: 6 },
  input: { borderWidth: 1, borderColor: brand.line, borderRadius: 12, minHeight: 46, paddingHorizontal: 12, paddingVertical: 10, color: brand.ink, backgroundColor: '#fff' },
  choiceRow: { gap: 8, marginTop: 2 },
  choiceButton: { flex: 1, minHeight: 42, borderRadius: 12, borderWidth: 1, borderColor: brand.line, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 8 },
  choiceButtonActive: { borderColor: brand.green2, backgroundColor: '#e7f1ec' },
  choiceText: { color: brand.ink, fontWeight: '700', fontSize: 13, textAlign: 'center' },
  choiceTextActive: { color: brand.green2 },
  readOnlyField: { padding: 12, borderRadius: 12, backgroundColor: '#f4f6f3' },
  consentRow: { alignItems: 'center', gap: 10, marginTop: 16 },
  checkbox: { width: 23, height: 23, borderWidth: 1.5, borderColor: brand.muted, borderRadius: 6, alignItems: 'center', justifyContent: 'center' },
  checkboxActive: { backgroundColor: brand.green2, borderColor: brand.green2 },
  checkboxMark: { color: '#fff', fontWeight: '900' },
  errorText: { color: brand.danger, fontWeight: '700', marginTop: 10, lineHeight: 20 },
  confirmation: { alignItems: 'center', justifyContent: 'center', paddingTop: 34 },
  confirmIcon: { width: 68, height: 68, borderRadius: 34, textAlign: 'center', textAlignVertical: 'center', overflow: 'hidden', backgroundColor: '#dcebe4', color: brand.green2, fontSize: 35, fontWeight: '900', marginBottom: 16 },
  statusList: { marginVertical: 16, gap: 14 },
  statusRow: { alignItems: 'center', gap: 10 },
  statusDot: { width: 13, height: 13, borderRadius: 7, backgroundColor: '#dce2df' },
  statusDotActive: { backgroundColor: brand.green2 },
  statusCurrent: { color: brand.green2, fontWeight: '900' },
  cancelBanner: { backgroundColor: '#fff0ee', padding: 12, borderRadius: 12, marginVertical: 12 },
  orderCard: { marginBottom: 10 },
  bottomBar: { borderTopWidth: 1, borderTopColor: brand.line, backgroundColor: '#ffffff', minHeight: 62, paddingHorizontal: 4, alignItems: 'center', justifyContent: 'space-around' },
  navButton: { flex: 1, minHeight: 56, alignItems: 'center', justifyContent: 'center' },
  navIcon: { fontSize: 18, color: brand.muted, textAlign: 'center' },
  navLabel: { color: brand.muted, fontSize: 10, fontWeight: '700', marginTop: 2, textAlign: 'center' },
  navActive: { color: brand.green2, fontWeight: '900' },
  navBadge: { position: 'absolute', top: -5, right: -9, minWidth: 15, height: 15, borderRadius: 8, backgroundColor: brand.gold, alignItems: 'center', justifyContent: 'center' },
  navBadgeText: { color: brand.green, fontSize: 9, fontWeight: '900' },
  toast: { position: 'absolute', bottom: 75, left: 14, right: 14, backgroundColor: brand.green, borderRadius: 13, padding: 12, alignItems: 'center' },
  toastText: { color: '#fff', fontWeight: '700', textAlign: 'center' },
});
