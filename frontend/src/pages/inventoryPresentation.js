export const productTypes = {
  WEIGHT_OR_VOLUME: "Loose product",
  PACKAGED: "Packaged product",
  SERVICE: "Grinding service"
};

export const statuses = {
  in: "In stock",
  low: "Low stock",
  out: "Out of stock",
  service: "Service"
};

export function stockStatus(product) {
  if (product.product_type === "SERVICE") return "service";
  if (Number(product.stock_quantity) === 0) return "out";
  return Number(product.stock_quantity) <= Number(product.minimum_stock) ? "low" : "in";
}

const priceFormat = new Intl.NumberFormat("en-PK", {
  style: "currency", currency: "PKR", currencyDisplay: "code",
  minimumFractionDigits: 2, maximumFractionDigits: 2
});

export function formatPrice(value) {
  return priceFormat.format(value);
}

export function availableStock(product) {
  return `${formatQuantity(product.stock_quantity)} ${product.unit}`;
}

const quantityFormat = new Intl.NumberFormat("en-PK", { maximumFractionDigits: 3 });
const signedQuantityFormat = new Intl.NumberFormat("en-PK", { maximumFractionDigits: 3, signDisplay: "exceptZero" });

export function formatQuantity(value, signed = false) {
  return (signed ? signedQuantityFormat : quantityFormat).format(value);
}

export function sortInventory(items, sort) {
  const [field, direction] = sort.split(":");
  const sign = direction === "desc" ? -1 : 1;
  return [...items].sort((a, b) => {
    const order = field === "name" ? a.name.localeCompare(b.name) : Number(a[field]) - Number(b[field]);
    return sign * order || a.id - b.id;
  });
}
