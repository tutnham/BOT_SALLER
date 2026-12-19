export type FamilyTile = {
  code: string
  label: string
  image_url: string
}

export type CatalogItem = {
  id: number
  title: string
  family: string
  image_url: string
  price_min: string
  variant_count: number
}

export type Variant = {
  sku_key: string
  label?: string
  price: string
  color?: string
  storage?: string
  region?: string
  sim?: string
  title?: string
}

export type ProductImage = { color: string; image_url: string }

export type Product = CatalogItem & { variants: Variant[]; images?: ProductImage[] }

export type Catalog = { families: FamilyTile[]; items: CatalogItem[] }

export type OrderResult = { id: number; status: string; total: string; created: boolean }

export type CartLine = {
  productId: number
  skuKey: string
  title: string
  label: string
  price: string
  qty: number
}

export type StaffProduct = CatalogItem & {
  hidden: boolean
  manual: boolean
  published: boolean
  family_code: string
  colors: string[]
}
