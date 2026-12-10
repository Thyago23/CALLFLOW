"""
Reglas de la facturación que garantiza la base de datos:

1. El comprobante emitido no cambia: solo se anula (con motivo), una vez, y no se borra. Su asiento y su cliente son de
   la misma empresa, y su asiento no se anula mientras el comprobante esté vigente.
2. Sus líneas se escriben al emitirlo y ya no se editan ni se borran; sus subtotales cuadran con el comprobante.
3. Un cobro (movimiento de caja o banco con factura) es una entrada de la misma empresa y del mismo cliente, no se
   registra en un comprobante anulado y lo cobrado no supera el total. Un cobro no cambia de comprobante.
4. Auditoría (core_registrocambio) de comprobantes y líneas.
"""
from django.db import migrations

from apps.core.sql import auditar

SQL = r"""
CREATE OR REPLACE FUNCTION contabilidad_factura_reglas() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Los comprobantes de venta no se borran: se anulan con motivo' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.estado <> 'EMITIDA' THEN
            RAISE EXCEPTION 'Un comprobante no se registra ya anulado' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM contabilidad_cliente WHERE id = NEW.cliente_id AND empresa_id = NEW.empresa_id) THEN
            RAISE EXCEPTION 'El cliente es de otra empresa' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM contabilidad_asiento WHERE id = NEW.asiento_id AND empresa_id = NEW.empresa_id
                       AND estado = 'CONTABILIZADO') THEN
            RAISE EXCEPTION 'El asiento del comprobante debe estar contabilizado y ser de la misma empresa'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.estado = 'ANULADA' THEN
        RAISE EXCEPTION 'El comprobante está anulado: ya no se modifica' USING ERRCODE = 'check_violation';
    END IF;
    IF (NEW.empresa_id, NEW.numero, NEW.fecha, NEW.cliente_id, NEW.vendedor_id, NEW.forma_pago, NEW.observaciones,
            NEW.subtotal_0, NEW.subtotal_iva, NEW.descuento, NEW.iva, NEW.total, NEW.asiento_id, NEW.registrado_por_id,
            NEW.creado_en)
            IS DISTINCT FROM
            (OLD.empresa_id, OLD.numero, OLD.fecha, OLD.cliente_id, OLD.vendedor_id, OLD.forma_pago, OLD.observaciones,
             OLD.subtotal_0, OLD.subtotal_iva, OLD.descuento, OLD.iva, OLD.total, OLD.asiento_id, OLD.registrado_por_id,
             OLD.creado_en) THEN
        RAISE EXCEPTION 'Los comprobantes de venta no se modifican: anúlelo y emita otro' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.estado = 'ANULADA' AND EXISTS (SELECT 1 FROM contabilidad_movimientofinanciero
                                          WHERE factura_id = NEW.id AND NOT anulado) THEN
        RAISE EXCEPTION 'El comprobante tiene cobros vigentes: anúlelos primero' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trg_factura_reglas BEFORE INSERT OR UPDATE OR DELETE ON contabilidad_factura
    FOR EACH ROW EXECUTE FUNCTION contabilidad_factura_reglas();

-- Las líneas solo se insertan, y solo mientras el comprobante no tenga cobros ni esté anulado (al emitirlo).
CREATE OR REPLACE FUNCTION contabilidad_linfac_reglas() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        -- El borrado en cascada no existe: el comprobante no se borra.
        RAISE EXCEPTION 'Las líneas de un comprobante de venta no se modifican ni se borran' USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM contabilidad_factura WHERE id = NEW.factura_id AND estado <> 'EMITIDA')
            OR EXISTS (SELECT 1 FROM contabilidad_movimientofinanciero WHERE factura_id = NEW.factura_id) THEN
        RAISE EXCEPTION 'No se agregan líneas a un comprobante anulado o ya cobrado' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trg_linfac_reglas BEFORE INSERT OR UPDATE OR DELETE ON contabilidad_lineafactura
    FOR EACH ROW EXECUTE FUNCTION contabilidad_linfac_reglas();

-- Al terminar la transacción de la emisión, las líneas tienen que cuadrar con los subtotales del comprobante.
CREATE OR REPLACE FUNCTION contabilidad_factura_cuadra() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    f RECORD;
    v_0 numeric; v_iva numeric; v_desc numeric; v_n integer;
BEGIN
    SELECT * INTO f FROM contabilidad_factura WHERE id = NEW.id;
    SELECT COUNT(*), COALESCE(SUM(subtotal) FILTER (WHERE tarifa_iva = 0), 0),
           COALESCE(SUM(subtotal) FILTER (WHERE tarifa_iva <> 0), 0), COALESCE(SUM(descuento), 0)
      INTO v_n, v_0, v_iva, v_desc
      FROM contabilidad_lineafactura WHERE factura_id = NEW.id;
    IF v_n = 0 OR v_0 <> f.subtotal_0 OR v_iva <> f.subtotal_iva OR v_desc <> f.descuento THEN
        RAISE EXCEPTION 'El comprobante N.º % no cuadra con sus líneas', f.numero USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER trg_factura_cuadra AFTER INSERT ON contabilidad_factura
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION contabilidad_factura_cuadra();

-- Cobros: movimientos de caja o banco ligados al comprobante.
CREATE OR REPLACE FUNCTION contabilidad_movfin_factura() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    f RECORD;
    v_cobrado numeric;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.factura_id IS DISTINCT FROM OLD.factura_id THEN
            RAISE EXCEPTION 'Un cobro no cambia de comprobante' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.factura_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT * INTO f FROM contabilidad_factura WHERE id = NEW.factura_id FOR UPDATE;
    IF f.estado <> 'EMITIDA' THEN
        RAISE EXCEPTION 'El comprobante N.º % está anulado: no se cobra', f.numero USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.tipo NOT IN ('INGRESO', 'DEPOSITO', 'TRANSF_REC') THEN
        RAISE EXCEPTION 'Un cobro es un ingreso, depósito o transferencia recibida' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.cliente_id IS DISTINCT FROM f.cliente_id
            OR NOT EXISTS (SELECT 1 FROM contabilidad_cuentafinanciera WHERE id = NEW.cuenta_id AND empresa_id = f.empresa_id) THEN
        RAISE EXCEPTION 'El cobro debe ser del mismo cliente y de la misma empresa que el comprobante'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT COALESCE(SUM(valor), 0) INTO v_cobrado FROM contabilidad_movimientofinanciero
     WHERE factura_id = f.id AND NOT anulado;
    IF v_cobrado + NEW.valor > f.total THEN
        RAISE EXCEPTION 'El cobro supera lo pendiente del comprobante N.º % (pendiente %)', f.numero, f.total - v_cobrado
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trg_movfin_factura BEFORE INSERT OR UPDATE ON contabilidad_movimientofinanciero
    FOR EACH ROW EXECUTE FUNCTION contabilidad_movfin_factura();

-- El asiento de un comprobante vigente no se anula por su cuenta: se anula junto con el comprobante (primero este).
CREATE OR REPLACE FUNCTION contabilidad_asiento_de_factura() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.estado = 'ANULADO' AND OLD.estado <> 'ANULADO'
            AND EXISTS (SELECT 1 FROM contabilidad_factura WHERE asiento_id = NEW.id AND estado = 'EMITIDA') THEN
        RAISE EXCEPTION 'El asiento es de un comprobante de venta vigente: anule el comprobante y se anula solo'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trg_asiento_de_factura BEFORE UPDATE ON contabilidad_asiento
    FOR EACH ROW EXECUTE FUNCTION contabilidad_asiento_de_factura();
"""

REVERSO = r"""
DROP TRIGGER IF EXISTS trg_asiento_de_factura ON contabilidad_asiento;
DROP FUNCTION IF EXISTS contabilidad_asiento_de_factura();
DROP TRIGGER IF EXISTS trg_movfin_factura ON contabilidad_movimientofinanciero;
DROP FUNCTION IF EXISTS contabilidad_movfin_factura();
DROP TRIGGER IF EXISTS trg_factura_cuadra ON contabilidad_factura;
DROP FUNCTION IF EXISTS contabilidad_factura_cuadra();
DROP TRIGGER IF EXISTS trg_linfac_reglas ON contabilidad_lineafactura;
DROP FUNCTION IF EXISTS contabilidad_linfac_reglas();
DROP TRIGGER IF EXISTS trg_factura_reglas ON contabilidad_factura;
DROP FUNCTION IF EXISTS contabilidad_factura_reglas();
"""

TABLAS_AUDITADAS = ["contabilidad_factura", "contabilidad_lineafactura"]


class Migration(migrations.Migration):

    dependencies = [
        ("contabilidad", "0006_facturacion"),
        ("core", "0017_rol_contador"),
    ]

    operations = [migrations.RunSQL(SQL, REVERSO)] + [migrations.RunSQL(*auditar(t)) for t in TABLAS_AUDITADAS]
