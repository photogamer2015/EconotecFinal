"""
Formularios de Econotec.
"""
import base64
import binascii

from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q
from decimal import Decimal, InvalidOperation
from .models import (
    Cliente, IngresoEquipo, Abono, SalidaEquipo,
    CategoriaEgreso, Egreso, AvisoPanel, NotificacionAsesora, InventarioItem,
    RepuestoTecnicoAdicional, SEDE_PREFIJOS, TIPOS_EQUIPO,
)
from .permisos import GRUPOS_TECNICO, GRUPOS_ADMIN, GRUPOS_ASESOR_COMERCIAL


User = get_user_model()


def _queryset_tecnicos():
    """
    Usuarios que pueden aparecer como "Técnico encargado" en el menú:
    - Pertenecen al grupo "Tecnicos" o "Tecnico".
    Solo usuarios activos. Se ordenan por nombre.
    """
    nombres_grupos = GRUPOS_TECNICO
    return (
        User.objects.filter(is_active=True)
        .filter(groups__name__in=nombres_grupos)
        .distinct()
        .order_by('first_name', 'username')
    )


def _queryset_asesores():
    """
    Usuarios que pueden aparecer como "Asesor Comercial" en el menú:
    - Pertenecen a los nombres de grupo listados en GRUPOS_ASESOR_COMERCIAL, O
    - Pertenecen a los grupos de admin, O
    - Son superusuarios.
    Solo usuarios activos. Se ordenan por nombre.
    """
    # Sólo los usuarios que pertenecen a alguno de los nombres de grupo
    # listados en GRUPOS_ASESOR_COMERCIAL. NO incluimos admins ni superusuarios.
    nombres_grupos = GRUPOS_ASESOR_COMERCIAL
    return (
        User.objects.filter(is_active=True)
        .filter(groups__name__in=nombres_grupos)
        .distinct()
        .order_by('first_name', 'username')
    )


# ─────────────────────────────────────────────────────────
# Inventario
# ─────────────────────────────────────────────────────────

class InventarioItemForm(forms.ModelForm):
    class Meta:
        model = InventarioItem
        fields = [
            'producto', 'marca', 'modelo', 'serie', 'estado',
            'causa_no_disponible', 'cantidad', 'costo', 'ubicacion',
            'observacion',
        ]
        widgets = {
            'producto': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Ej.: Tarjeta lógica, laptop, impresora completa',
                'autocomplete': 'off',
            }),
            'marca': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Ej.: HP, Epson, Lenovo',
                'autocomplete': 'off',
            }),
            'modelo': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Ej.: LaserJet Pro M404, ThinkPad T480',
                'autocomplete': 'off',
            }),
            'serie': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Serie si aplica',
                'autocomplete': 'off',
            }),
            'estado': forms.Select(attrs={'class': 'form-input'}),
            'causa_no_disponible': forms.Select(attrs={'class': 'form-input'}),
            'cantidad': forms.NumberInput(attrs={
                'class': 'form-input',
                'min': '0',
                'inputmode': 'numeric',
                'placeholder': '1',
            }),
            'costo': forms.NumberInput(attrs={
                'class': 'form-input',
                'min': '0',
                'step': '0.01',
                'inputmode': 'decimal',
                'placeholder': '0.00',
            }),
            'ubicacion': forms.Select(attrs={'class': 'form-input'}),
            'observacion': forms.Textarea(attrs={
                'class': 'form-input',
                'rows': 3,
                'placeholder': 'Observación opcional del inventario',
            }),
        }

    def __init__(
        self,
        *args,
        sede_slug='',
        categoria_slug='',
        tipo_slug='',
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.sede_slug = sede_slug or getattr(self.instance, 'sede', '')
        self.categoria_slug = categoria_slug or getattr(self.instance, 'categoria', '')
        self.tipo_slug = tipo_slug or getattr(self.instance, 'tipo', '')
        self.fields['serie'].required = False
        self.fields['observacion'].required = False
        for field_name, field in self.fields.items():
            if field_name not in {'serie', 'causa_no_disponible', 'observacion'}:
                field.required = True
        self.fields['causa_no_disponible'].required = False
        if sede_slug == 'guayaquil':
            self.fields['ubicacion'].choices = [
                ('guayaquil_norte', 'Guayaquil Norte'),
                ('guayaquil_centro', 'Guayaquil Centro'),
            ]
        elif sede_slug == 'quito':
            self.fields['ubicacion'].choices = [
                ('quito', 'Quito'),
            ]
            self.fields['ubicacion'].initial = 'quito'

    def clean_cantidad(self):
        cantidad = self.cleaned_data.get('cantidad') or 0
        if cantidad < 0:
            raise forms.ValidationError('La cantidad no puede ser negativa.')
        return cantidad

    def clean_costo(self):
        costo = self.cleaned_data.get('costo') or 0
        if costo < 0:
            raise forms.ValidationError('El costo no puede ser negativo.')
        return costo

    def clean(self):
        cleaned_data = super().clean()
        estado = cleaned_data.get('estado')
        causa = cleaned_data.get('causa_no_disponible')
        if estado == 'no_disponible':
            if not causa:
                self.add_error(
                    'causa_no_disponible',
                    'Indica la causa por la que este producto no está disponible.',
                )
        else:
            cleaned_data['causa_no_disponible'] = ''

        return cleaned_data


# ─────────────────────────────────────────────────────────
# Cliente
# ─────────────────────────────────────────────────────────

class ClienteForm(forms.ModelForm):
    class Meta:
        model = Cliente
        fields = ['cedula', 'nombres', 'whatsapp', 'correo', 'sector', 'sector_otro']
        widgets = {
            'cedula': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Ej.:0919254458',
                'pattern': '[0-9]+',
                'inputmode': 'numeric',
                'autocomplete': 'off',
                'autocapitalize': 'off',
                'spellcheck': 'false',
                'title': 'Por favor ingrese solo números.',
                'oninvalid': 'this.setCustomValidity("Por favor ingrese solo valores numéricos para Cédula o RUC.")',
                'oninput': 'this.setCustomValidity("")',
            }),
            'nombres': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Ej.: David Guevara',
                'autocomplete': 'name',
                'autocapitalize': 'words',
            }),
            'whatsapp': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Ej.:0996345364',
                'pattern': '[0-9]+',
                'inputmode': 'tel',
                'autocomplete': 'tel',
                'autocapitalize': 'off',
                'spellcheck': 'false',
                'title': 'Por favor ingrese solo números.',
                'oninvalid': 'this.setCustomValidity("Por favor ingrese solo números para el WhatsApp.")',
                'oninput': 'this.setCustomValidity("")',
            }),
            'correo': forms.EmailInput(attrs={
                'class': 'form-input', 'placeholder': 'Ej.: cliente@correo.com',
                # El navegador acepta «cliente@gmail»; el servidor exige el dominio completo.
                'pattern': r'[^@\s]+@[^@\s]+\.[^@\s.]{2,}',
                'inputmode': 'email',
                'autocomplete': 'email',
                'autocapitalize': 'off',
                'spellcheck': 'false',
                'title': 'Por favor ingrese un correo válido.',
                'oninvalid': 'this.setCustomValidity("Por favor incluya un signo @ y el dominio en la dirección de correo.")',
                'oninput': 'this.setCustomValidity("")',
            }),
            'sector': forms.Select(attrs={'class': 'form-input'}),
            'sector_otro': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Especificar sector si elegiste "Otro"',
                'autocomplete': 'off',
            }),
        }


# ─────────────────────────────────────────────────────────
# Ingreso de equipo
# ─────────────────────────────────────────────────────────

class IngresoEquipoForm(forms.ModelForm):
    """
    Formulario que replica fielmente la hoja "Solicitud de Ingreso" de Econotec.
    El cliente NO se incluye aquí; se maneja aparte (ClienteForm) en la vista.
    """
    a_domicilio = forms.ChoiceField(
        choices=[('si', 'Sí'), ('no', 'No')],
        initial='no',
        required=False,
        widget=forms.RadioSelect,
        label='A domicilio',
    )

    def clean_a_domicilio(self):
        # Los formularios anteriores que omitan el campo conservan su valor.
        return self.cleaned_data.get('a_domicilio') or self.instance.a_domicilio

    valor_domicilio = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal('0.00'),
        initial=Decimal('10.00'), required=False, label='Valor a domicilio (USD)',
        widget=forms.NumberInput(attrs={
            'class': 'form-input', 'step': '0.01', 'min': '0', 'readonly': True,
        }),
    )

    def clean_valor_domicilio(self):
        valor = self.cleaned_data.get('valor_domicilio')
        return self.instance.valor_domicilio if valor is None else valor

    CAMPOS_DIAGNOSTICO = [
        'diagnostico_inmediato',
        'valor_diagnostico',
        'diagnostico_metodo',
        'diagnostico_banco',
        'diagnostico_banco_otro',
        'diagnostico_tarjeta_app',
        'diagnostico_comprobante_url',
        'diagnostico_monto_1',
        'diagnostico_metodo_1',
        'diagnostico_banco_1',
        'diagnostico_monto_2',
        'diagnostico_metodo_2',
        'diagnostico_banco_2',
    ]

    VALOR_ACORDADO_ESTADOS = [
        ('si', 'Sí'),
        ('no', 'No / pendiente de valor'),
    ]
    VALOR_ACORDADO_MINIMO = Decimal('1.00')
    VALOR_ACORDADO_ERROR_MINIMO = 'El valor debe ser igual o mayor a $1.00.'
    ESTADO_NO_QUISO_REPARAR = 'final_no_quiso_reparar'
    ESTADO_NO_SE_PUDO_REPARAR = 'final_no_se_pudo_reparar'
    ESTADOS_NEGATIVOS_RAPIDOS = {
        ESTADO_NO_QUISO_REPARAR: 'no_quiso_reparar',
        ESTADO_NO_SE_PUDO_REPARAR: 'sin_solucion',
    }

    FIRMA_CLIENTE_OPCIONES = [
        ('si', 'Sí'),
        ('no', 'No firma'),
    ]

    firma_cliente_opcion = forms.ChoiceField(
        choices=FIRMA_CLIENTE_OPCIONES,
        required=False,
        widget=forms.RadioSelect(attrs={'class': 'firma-cliente-radio'}),
        label='Firma del cliente'
    )

    # Con "Sí" se guarda una ObservacionEquipo (con fecha y autor) que se
    # muestra en el detalle del equipo.
    OBSERVACION_OPCIONES = [
        ('si', 'Sí'),
        ('no', 'No'),
    ]
    OBSERVACION_MAX_CARACTERES = 2000

    agregar_observacion = forms.ChoiceField(
        choices=OBSERVACION_OPCIONES,
        initial='no',
        required=False,
        widget=forms.RadioSelect(attrs={'class': 'observacion-radio'}),
        label='¿Desea agregar una observación?',
    )
    observacion_nueva = forms.CharField(
        required=False,
        max_length=OBSERVACION_MAX_CARACTERES,
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 3,
            'id': 'id_observacion_nueva',
            'placeholder': 'Ej.: El cliente pide que lo llamen antes de cambiar piezas.',
        }),
        label='Observación',
    )

    valor_acordado = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-input', 
            'placeholder': 'Ej.: 25.00',
            'inputmode': 'decimal',
            'autocomplete': 'off',
        }),
        label='Valor acordado (USD)'
    )


    class Meta:
        model = IngresoEquipo
        fields = [
            'numero_factura',
            'asesor_comercial', 'tecnico_encargado', 'fecha_ingreso',
            'a_domicilio', 'valor_domicilio', 'tipo_equipo', 'tipo_equipo_otro',
            'marca', 'modelo_serie', 'serie', 'accesorios_entregados',
            'problema_reportado', 'firma_cliente', 'firma_cliente_imagen',
            'diagnostico_inmediato', 'valor_diagnostico',
            'valor_acordado', 'abono_anticipo',
            'compra_metodo_pago', 'compra_banco', 'compra_banco_otro',
            'compra_tarjeta_app', 'compra_comprobante_url',
            'compra_monto_1', 'compra_metodo_1', 'compra_banco_1', 'compra_banco_otro_1', 'compra_tarjeta_app_1',
            'compra_monto_2', 'compra_metodo_2', 'compra_banco_2', 'compra_banco_otro_2', 'compra_tarjeta_app_2',
            'diagnostico_metodo', 'diagnostico_banco', 'diagnostico_banco_otro',
            'diagnostico_tarjeta_app', 'diagnostico_comprobante_url',
            'diagnostico_monto_1', 'diagnostico_metodo_1', 'diagnostico_banco_1',
            'diagnostico_monto_2', 'diagnostico_metodo_2', 'diagnostico_banco_2',
            'anticipo_metodo', 'anticipo_banco', 'anticipo_banco_otro',
            'anticipo_tarjeta_app', 'anticipo_comprobante_url',
            'anticipo_monto_1', 'anticipo_metodo_1', 'anticipo_banco_1',
            'anticipo_monto_2', 'anticipo_metodo_2', 'anticipo_banco_2',
            'estado', 'subestado_reparacion', 'subestado_entregado',
            'equipo_garantia', 'equipo_garantia_manual', 'motivo_garantia',
        ]
        widgets = {
            'numero_factura': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': '(opcional)',
                'autocomplete': 'off', 'autocapitalize': 'characters',
            }),
            'asesor_comercial': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Ej.: Kimberly',
                'autocomplete': 'off', 'autocapitalize': 'words',
            }),
            'tecnico_encargado': forms.Select(attrs={'class': 'form-input'}),
            'fecha_ingreso': forms.DateInput(attrs={'class': 'form-input', 'type': 'date'}, format='%Y-%m-%d'),
            'tipo_equipo': forms.Select(attrs={'class': 'form-input', 'id': 'id_tipo_equipo'}),
            'tipo_equipo_otro': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Solo si elegiste "Otros equipos"',
                'autocomplete': 'off',
                'autocapitalize': 'words',
            }),
            'marca': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Ej.: BlackBerry',
                'autocomplete': 'off',
                'autocapitalize': 'words',
                'spellcheck': 'false',
            }),
            'modelo_serie': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Ej.: Curve 9320',
                'autocomplete': 'off',
                'autocapitalize': 'characters',
                'spellcheck': 'false',
            }),
            'serie': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Ej.: SN123456 (opcional)',
                'autocomplete': 'off',
                'autocapitalize': 'characters',
                'spellcheck': 'false',
            }),
            'accesorios_entregados': forms.Textarea(attrs={
                'class': 'form-input', 'rows': 2,
                'placeholder': 'Cargador, cable HDMI, control, etc.',
            }),
            'problema_reportado': forms.Textarea(attrs={
                'class': 'form-input', 'rows': 3,
                'placeholder': 'Describa el problema reportado por el cliente...',
            }),
            'firma_cliente': forms.HiddenInput(attrs={
                'id': 'id_firma_cliente_check',
            }),
            'firma_cliente_imagen': forms.HiddenInput(attrs={
                'id': 'id_firma_cliente_imagen',
            }),
            'diagnostico_inmediato': forms.Select(attrs={'class': 'form-input'}),
            'valor_diagnostico': forms.NumberInput(attrs={
                'class': 'form-input', 'step': '0.01', 'min': '0',
            }),
            'abono_anticipo': forms.NumberInput(attrs={
                'class': 'form-input', 'step': '0.01', 'min': '0',
            }),
            'compra_metodo_pago': forms.Select(attrs={'class': 'form-input', 'id': 'id_compra_metodo_pago'}),
            'compra_banco': forms.Select(attrs={'class': 'form-input', 'id': 'id_compra_banco'}),
            'compra_banco_otro': forms.TextInput(attrs={'class': 'form-input', 'id': 'id_compra_banco_otro', 'placeholder': 'Especificar banco'}),
            'compra_tarjeta_app': forms.Select(attrs={'class': 'form-input', 'id': 'id_compra_tarjeta_app'}),
            'compra_comprobante_url': forms.URLInput(attrs={'class': 'form-input', 'id': 'id_compra_comprobante_url', 'placeholder': 'Link del comprobante'}),
            'compra_monto_1': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0', 'id': 'id_compra_monto_1'}),
            'compra_metodo_1': forms.Select(attrs={'class': 'form-input', 'id': 'id_compra_metodo_1'}),
            'compra_banco_1': forms.Select(attrs={'class': 'form-input', 'id': 'id_compra_banco_1'}),
            'compra_banco_otro_1': forms.TextInput(attrs={'class': 'form-input', 'id': 'id_compra_banco_otro_1', 'placeholder': 'Otro banco'}),
            'compra_tarjeta_app_1': forms.Select(attrs={'class': 'form-input', 'id': 'id_compra_tarjeta_app_1'}),
            'compra_monto_2': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0', 'id': 'id_compra_monto_2'}),
            'compra_metodo_2': forms.Select(attrs={'class': 'form-input', 'id': 'id_compra_metodo_2'}),
            'compra_banco_2': forms.Select(attrs={'class': 'form-input', 'id': 'id_compra_banco_2'}),
            'compra_banco_otro_2': forms.TextInput(attrs={'class': 'form-input', 'id': 'id_compra_banco_otro_2', 'placeholder': 'Otro banco'}),
            'compra_tarjeta_app_2': forms.Select(attrs={'class': 'form-input', 'id': 'id_compra_tarjeta_app_2'}),
            'diagnostico_metodo': forms.Select(attrs={'class': 'form-input', 'id': 'id_diagnostico_metodo'}),
            'diagnostico_banco': forms.Select(attrs={'class': 'form-input', 'id': 'id_diagnostico_banco'}),
            'diagnostico_banco_otro': forms.TextInput(attrs={'class': 'form-input', 'id': 'id_diagnostico_banco_otro', 'placeholder': 'Especificar banco'}),
            'diagnostico_tarjeta_app': forms.Select(attrs={'class': 'form-input', 'id': 'id_diagnostico_tarjeta_app'}),
            'diagnostico_comprobante_url': forms.URLInput(attrs={'class': 'form-input', 'id': 'id_diagnostico_comprobante_url', 'placeholder': 'Link a la imagen'}),
            'diagnostico_monto_1': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0', 'id': 'id_diagnostico_monto_1'}),
            'diagnostico_metodo_1': forms.Select(attrs={'class': 'form-input', 'id': 'id_diagnostico_metodo_1'}),
            'diagnostico_banco_1': forms.Select(attrs={'class': 'form-input', 'id': 'id_diagnostico_banco_1'}),
            'diagnostico_monto_2': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0', 'id': 'id_diagnostico_monto_2'}),
            'diagnostico_metodo_2': forms.Select(attrs={'class': 'form-input', 'id': 'id_diagnostico_metodo_2'}),
            'diagnostico_banco_2': forms.Select(attrs={'class': 'form-input', 'id': 'id_diagnostico_banco_2'}),
            'anticipo_metodo': forms.Select(attrs={'class': 'form-input', 'id': 'id_anticipo_metodo'}),
            'anticipo_banco': forms.Select(attrs={'class': 'form-input', 'id': 'id_anticipo_banco'}),
            'anticipo_banco_otro': forms.TextInput(attrs={'class': 'form-input', 'id': 'id_anticipo_banco_otro', 'placeholder': 'Especificar banco'}),
            'anticipo_tarjeta_app': forms.Select(attrs={'class': 'form-input', 'id': 'id_anticipo_tarjeta_app'}),
            'anticipo_comprobante_url': forms.URLInput(attrs={'class': 'form-input', 'id': 'id_anticipo_comprobante_url', 'placeholder': 'Link a la imagen'}),
            'anticipo_monto_1': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0', 'id': 'id_anticipo_monto_1'}),
            'anticipo_metodo_1': forms.Select(attrs={'class': 'form-input', 'id': 'id_anticipo_metodo_1'}),
            'anticipo_banco_1': forms.Select(attrs={'class': 'form-input', 'id': 'id_anticipo_banco_1'}),
            'anticipo_monto_2': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0', 'id': 'id_anticipo_monto_2'}),
            'anticipo_metodo_2': forms.Select(attrs={'class': 'form-input', 'id': 'id_anticipo_metodo_2'}),
            'anticipo_banco_2': forms.Select(attrs={'class': 'form-input', 'id': 'id_anticipo_banco_2'}),
            'estado': forms.Select(attrs={'class': 'form-input', 'id': 'id_estado_equipo'}),
            'subestado_reparacion': forms.Select(attrs={'class': 'form-input'}),
            'subestado_entregado': forms.Select(attrs={'class': 'form-input'}),
            'equipo_garantia': forms.Select(attrs={'class': 'form-input', 'id': 'id_equipo_garantia'}),
            'equipo_garantia_manual': forms.TextInput(attrs={
                'class': 'form-input',
                'id': 'id_equipo_garantia_manual',
                'placeholder': 'Ej: G1000 — Epson L29302 (Manual)'
            }),
            'motivo_garantia': forms.Textarea(attrs={'class': 'form-input', 'rows': 2, 'id': 'id_motivo_garantia'}),
        }

    def __init__(self, *args, **kwargs):
        self.permitir_finalizacion_rapida = kwargs.pop(
            'permitir_finalizacion_rapida',
            False,
        )
        super().__init__(*args, **kwargs)
        self.salida_registrada = None
        self.estado_bloqueado_por_salida = False
        self.estado_bloqueado_valor = None
        self.subestado_bloqueado_valor = ''
        if self.instance and self.instance.pk:
            try:
                self.salida_registrada = self.instance.salida
            except IngresoEquipo.salida.RelatedObjectDoesNotExist:
                self.salida_registrada = None
            self.estado_bloqueado_por_salida = self.salida_registrada is not None
            if self.estado_bloqueado_por_salida:
                self.estado_bloqueado_valor = (
                    'cortesia'
                    if self.salida_registrada.estado_reparacion == 'cortesia'
                    else (
                        'garantia'
                        if self.salida_registrada.estado_reparacion in ('garantia', 'garantia_fallos_adicionales')
                        else 'entregado'
                    )
                )
                self.subestado_bloqueado_valor = {
                    'pendiente_retiro': 'pendiente_retiro',
                    'retirado': 'con_solucion',
                    'cliente_no_acepta': 'no_quiso_reparar',
                    'no_reparable': 'sin_solucion',
                }.get(self.salida_registrada.estado_reparacion, '')
                self.initial['estado'] = self.estado_bloqueado_valor
                self.initial['subestado_reparacion'] = ''
                self.initial['subestado_entregado'] = self.subestado_bloqueado_valor
        
        # Hacer obligatorios los campos de personal
        self.fields['tecnico_encargado'].required = True
        self.fields['modelo_serie'].required = True
        self.fields['serie'].required = False
        self.fields['equipo_garantia'].required = False
        self.fields['equipo_garantia_manual'].required = False
        self.fields['firma_cliente'].required = False
        self.fields['firma_cliente_imagen'].required = False
        # Solo es obligatorio para el estado "Equipo a comprar"; el resto del
        # formulario (incluidas ventas y reparaciones normales) no lo usa.
        self.fields['compra_metodo_pago'].required = False
        if not self.is_bound:
            self.fields['compra_metodo_pago'].initial = 'efectivo'
        self.fields['firma_cliente_opcion'].initial = self._firma_cliente_opcion_inicial()
        self.fields['valor_acordado_estado'] = forms.ChoiceField(
            choices=self.VALOR_ACORDADO_ESTADOS,
            required=False,
            initial=self._valor_acordado_estado_inicial(),
            widget=forms.RadioSelect(attrs={'class': 'valor-acordado-radio'}),
            label='¿El técnico ya tiene el valor acordado?'
        )
        if self.estado_bloqueado_por_salida:
            self.initial['valor_acordado_estado'] = 'si' if self.instance.valor_acordado is not None else 'no'
            self.initial['valor_acordado'] = (
                f'{self.instance.valor_acordado:.2f}'
                if self.instance.valor_acordado is not None
                else ''
            )
            self.fields['valor_acordado_estado'].disabled = True
            self.fields['valor_acordado_estado'].required = False
            self.fields['valor_acordado'].disabled = True
            self.fields['valor_acordado'].required = False
            self.fields['valor_acordado'].widget.attrs.update({
                'class': 'form-input estado-lock-input',
                'aria-describedby': 'valor-salida-lock',
            })
            for nombre in self.CAMPOS_DIAGNOSTICO:
                self.fields[nombre].disabled = True
                self.fields[nombre].required = False
                self.fields[nombre].widget.attrs.update({
                    'class': 'form-input estado-lock-input',
                    'aria-describedby': 'diagnostico-salida-lock',
                })
        
        # Limita los técnicos disponibles a los del grupo "Tecnicos" + admins activos
        self.fields['tecnico_encargado'].queryset = _queryset_tecnicos()
        self.fields['tecnico_encargado'].empty_label = '— Selecciona un técnico —'
        # Mostrar el nombre completo en el menú (no el username)
        self.fields['tecnico_encargado'].label_from_instance = (
            lambda u: (
                f'{u.first_name} {u.last_name}'.strip()
                or u.username
            )
        )
        if not self.is_bound and self.instance and self.instance.pk and self.instance.valor_acordado is None:
            self.initial['valor_acordado'] = ''
        # Convertir el campo asesor_comercial (modelo CharField) a un ChoiceField
        # poblado con los usuarios del grupo de asesores (y admins), mostrando
        # el nombre completo como etiqueta y guardando el nombre como valor.
        asesores_qs = _queryset_asesores()
        choices = [('', '— Selecciona un asesor —')] + [
            ((f'{u.first_name} {u.last_name}'.strip() or u.username),
             (f'{u.first_name} {u.last_name}'.strip() or u.username))
            for u in asesores_qs
        ]
        # Asegura que el valor actual (en modo edición) esté entre las opciones
        try:
            actual = (self.instance.asesor_comercial or '').strip()
        except Exception:
            actual = ''
        if actual and not any(str(actual) == str(ch[0]) for ch in choices):
            choices.insert(1, (actual, actual))

        # Reemplaza el campo por un ChoiceField con widget Select
        self.fields['asesor_comercial'] = forms.ChoiceField(
            choices=choices,
            required=True,
            widget=forms.Select(attrs={'class': 'form-input'})
        )
        
        if self.is_bound and 'cli-cedula' in self.data:
            cedula = self.data.get('cli-cedula', '').strip()
            cliente = Cliente.objects.filter(cedula=cedula).first()
            if cliente:
                self.fields['equipo_garantia'].queryset = IngresoEquipo.objects.filter(cliente=cliente).order_by('-creado')
                self.fields['equipo_garantia'].empty_label = '— Selecciona un equipo anterior —'
            else:
                self.fields['equipo_garantia'].queryset = IngresoEquipo.objects.none()
                self.fields['equipo_garantia'].empty_label = '— Sin equipo registrado —'
        elif self.instance and self.instance.pk and self.instance.cliente_id:
            self.fields['equipo_garantia'].queryset = IngresoEquipo.objects.filter(cliente_id=self.instance.cliente_id).order_by('-creado')
            self.fields['equipo_garantia'].empty_label = '— Selecciona un equipo anterior —'
        else:
            self.fields['equipo_garantia'].queryset = IngresoEquipo.objects.none()
            self.fields['equipo_garantia'].empty_label = '— Sin equipo registrado —'

        self.fields['equipo_garantia'].label_from_instance = lambda eq: f"{eq.codigo_equipo} — {eq.marca} {eq.modelo_serie_detalle} ({eq.creado.strftime('%d/%m/%Y')})"

        # En ingresos normales no se escoge "Entregado" desde este formulario.
        # Cuando ya existe una salida, el estado queda bloqueado y se muestra el
        # estado visual derivado de la salida para no caer en "Ingresado".
        if 'estado' in self.fields:
            if self.estado_bloqueado_por_salida:
                self.fields['estado'].choices = [
                    (self.estado_bloqueado_valor, self.instance.estado_visual_display)
                ]
                self.fields['estado'].disabled = True
                self.fields['estado'].required = False
                self.fields['estado'].widget.attrs.update({
                    'class': 'form-input estado-lock-input',
                    'aria-describedby': 'estado-salida-lock',
                })
                for nombre in ('subestado_reparacion', 'subestado_entregado'):
                    self.fields[nombre].disabled = True
                    self.fields[nombre].required = False
                    self.fields[nombre].widget.attrs.update({
                        'class': 'form-input estado-lock-input',
                    })
            else:
                choices_estado = list(self.fields['estado'].choices)
                if self.permitir_finalizacion_rapida:
                    choices_finalizacion = []
                    for choice in choices_estado:
                        if choice[0] == 'entregado':
                            choices_finalizacion.extend([
                                (
                                    self.ESTADO_NO_QUISO_REPARAR,
                                    'Cliente no quiso reparar',
                                ),
                                (
                                    self.ESTADO_NO_SE_PUDO_REPARAR,
                                    'No se pudo reparar',
                                ),
                            ])
                        else:
                            choices_finalizacion.append(choice)
                    self.fields['estado'].choices = choices_finalizacion
                else:
                    self.fields['estado'].choices = [
                        choice
                        for choice in choices_estado
                        if choice[0] != 'entregado'
                    ]

    def _valor_acordado_estado_inicial(self):
        if self.is_bound:
            return None
        if self.instance and self.instance.pk:
            return 'si' if self.instance.valor_acordado is not None else 'no'

        valor = self.initial.get('valor_acordado')
        if valor in (None, ''):
            return 'no'
        valor = str(valor).strip()
        if valor in ['.', '-', '—', '_', ',']:
            return 'no'
        return 'si'

    def _firma_cliente_opcion_inicial(self):
        if self.is_bound:
            return None

        valor = self.initial.get('firma_cliente_opcion')
        if valor in ('si', 'no'):
            return valor

        if self.instance and self.instance.pk:
            return 'si' if self.instance.firma_cliente and self.instance.firma_cliente_imagen else 'no'

        return None

    def clean_valor_acordado(self):
        if self.estado_bloqueado_por_salida:
            return self.instance.valor_acordado

        estado_equipo = ''
        if self.is_bound:
            estado_equipo = (self.data.get(self.add_prefix('estado')) or '').strip()
        if estado_equipo in self.ESTADOS_NEGATIVOS_RAPIDOS:
            return Decimal('0.00')
        if estado_equipo in ('garantia', 'cortesia'):
            return Decimal('0.00')
        if estado_equipo == 'donado':
            return Decimal('0.00')

        estado = ''
        if self.is_bound:
            estado = (self.data.get(self.add_prefix('valor_acordado_estado')) or '').strip()
        if estado in ('no', 'pendiente'):
            return None

        val = self.cleaned_data.get('valor_acordado')
        if not val:
            return None
        val = str(val).strip()
        if val in ['.', '-', '—', '_', ',']:
            return None
        normalizado = val.replace(',', '.')
        partes = normalizado.split('.', 1)
        entero = partes[0]
        decimales = partes[1] if len(partes) == 2 else ''
        if (
            normalizado.count('.') > 1
            or not entero
            or not entero.isdigit()
            or (len(partes) == 2 and (not decimales or not decimales.isdigit()))
            or len(decimales) > 2
        ):
            raise forms.ValidationError("Ingrese un monto válido o marca No / Pendiente si aún no hay valor acordado.")
        if len(entero) > 1 and entero.startswith('0'):
            raise forms.ValidationError(self.VALOR_ACORDADO_ERROR_MINIMO)
        try:
            valor = Decimal(normalizado)
        except InvalidOperation:
            raise forms.ValidationError("Ingrese un monto válido o marca No / Pendiente si aún no hay valor acordado.")
        if valor < self.VALOR_ACORDADO_MINIMO:
            raise forms.ValidationError(self.VALOR_ACORDADO_ERROR_MINIMO)
        return valor

    def clean_firma_cliente_imagen(self):
        valor = (self.cleaned_data.get('firma_cliente_imagen') or '').strip()
        if not valor:
            return ''

        prefijo = 'data:image/png;base64,'
        if not valor.startswith(prefijo):
            raise forms.ValidationError('La firma debe ser una imagen PNG válida.')

        payload = valor[len(prefijo):]
        if len(payload) > 700000:
            raise forms.ValidationError('La firma es demasiado grande. Vuelve a firmar.')

        try:
            base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            raise forms.ValidationError('La firma no se pudo leer. Vuelve a firmar.')

        return valor

    def clean(self):
        """
        Limpia los sub-estados cuando no aplican según el estado padre.
        Así se evita que queden datos colgados si el usuario cambia el estado.
        """
        cleaned = super().clean()
        estado_solicitado = cleaned.get('estado')
        subestado_negativo = self.ESTADOS_NEGATIVOS_RAPIDOS.get(estado_solicitado)
        es_finalizacion_negativa_rapida = bool(
            self.permitir_finalizacion_rapida and subestado_negativo
        )
        if es_finalizacion_negativa_rapida:
            cleaned['estado'] = 'entregado'
            cleaned['subestado_entregado'] = subestado_negativo
        elif self.permitir_finalizacion_rapida and estado_solicitado == 'entregado':
            cleaned['subestado_entregado'] = 'pendiente_retiro'
        estado = cleaned.get('estado')
        estado_administrativo = estado in ('donado', 'equipo_a_comprar')
        valor_acordado_estado = cleaned.get('valor_acordado_estado')
        firma_cliente_opcion = cleaned.get('firma_cliente_opcion')
        firma_cliente_imagen = cleaned.get('firma_cliente_imagen')
        if estado_administrativo:
            cleaned['firma_cliente'] = False
            cleaned['firma_cliente_imagen'] = ''
            cleaned['firma_cliente_opcion'] = 'no'
        elif firma_cliente_opcion == 'si':
            if not firma_cliente_imagen:
                self.add_error('firma_cliente_opcion', 'Captura la firma del cliente o selecciona No firma.')
            cleaned['firma_cliente'] = bool(firma_cliente_imagen)
        elif firma_cliente_opcion == 'no':
            cleaned['firma_cliente'] = False
            cleaned['firma_cliente_imagen'] = ''
        else:
            self.add_error('firma_cliente_opcion', 'Selecciona Sí o No firma para continuar.')

        # Donado / Equipo a comprar ya usan "Problema reportado" como observación.
        observacion = (cleaned.get('observacion_nueva') or '').strip()
        if cleaned.get('agregar_observacion') == 'si' and not estado_administrativo:
            if not observacion and 'observacion_nueva' not in self.errors:
                self.add_error('observacion_nueva', 'Escribe la observación o selecciona No.')
            cleaned['observacion_nueva'] = observacion
        else:
            cleaned['agregar_observacion'] = 'no'
            cleaned['observacion_nueva'] = ''

        if self.estado_bloqueado_por_salida:
            cleaned['valor_acordado'] = self.instance.valor_acordado
        elif es_finalizacion_negativa_rapida:
            cleaned['valor_acordado'] = Decimal('0.00')
        elif estado in ('garantia', 'cortesia'):
            cleaned['valor_acordado'] = Decimal('0.00')
        elif valor_acordado_estado in ('no', 'pendiente'):
            cleaned['valor_acordado'] = None
        elif valor_acordado_estado == 'si' and cleaned.get('valor_acordado') is None:
            self.add_error(
                'valor_acordado',
                'Ingresa el valor acordado o marca No / pendiente de valor.'
            )
        
        if self.estado_bloqueado_por_salida:
            cleaned['estado'] = self.estado_bloqueado_valor
            cleaned['subestado_reparacion'] = ''
            cleaned['subestado_entregado'] = self.subestado_bloqueado_valor
        elif estado == 'en_reparacion':
            if not cleaned.get('subestado_reparacion'):
                self.add_error('subestado_reparacion', 'Debe seleccionar un detalle obligatorio para la reparación.')
            cleaned['subestado_entregado'] = ''
        elif estado == 'entregado':
            if not cleaned.get('subestado_entregado'):
                self.add_error('subestado_entregado', 'Debe seleccionar cómo se entregó el equipo.')
            elif (
                self.permitir_finalizacion_rapida
                and cleaned.get('subestado_entregado') in ('con_solucion', 'pendiente_retiro')
                and cleaned.get('valor_acordado') is None
            ):
                self.add_error(
                    'valor_acordado',
                    'Registra el valor acordado para finalizar un equipo reparado.',
                )
            cleaned['subestado_reparacion'] = ''
        else:
            cleaned['subestado_reparacion'] = ''
            cleaned['subestado_entregado'] = ''

        if self.estado_bloqueado_por_salida:
            cleaned['equipo_garantia'] = self.instance.equipo_garantia
            cleaned['equipo_garantia_manual'] = self.instance.equipo_garantia_manual or ''
            cleaned['motivo_garantia'] = self.instance.motivo_garantia or ''
        elif estado == 'garantia':
            motivo = cleaned.get('motivo_garantia')
            if not motivo or not motivo.strip():
                self.add_error('motivo_garantia', 'Debe indicar obligatoriamente el motivo de la garantía.')
        else:
            cleaned['equipo_garantia'] = None
            cleaned['equipo_garantia_manual'] = ''
            cleaned['motivo_garantia'] = ''

        if self.estado_bloqueado_por_salida:
            for nombre in self.CAMPOS_DIAGNOSTICO:
                cleaned[nombre] = getattr(self.instance, nombre)
        elif (
            es_finalizacion_negativa_rapida
            or estado in ('garantia', 'cortesia', 'donado', 'equipo_a_comprar')
        ):
            cleaned['diagnostico_inmediato'] = 'no'
            cleaned['valor_diagnostico'] = Decimal('0.00')
            cleaned['diagnostico_metodo'] = 'efectivo'
            cleaned['diagnostico_banco'] = ''
            cleaned['diagnostico_banco_otro'] = ''
            cleaned['diagnostico_tarjeta_app'] = ''
            cleaned['diagnostico_comprobante_url'] = ''
            cleaned['diagnostico_monto_1'] = None
            cleaned['diagnostico_metodo_1'] = ''
            cleaned['diagnostico_banco_1'] = ''
            cleaned['diagnostico_monto_2'] = None
            cleaned['diagnostico_metodo_2'] = ''
            cleaned['diagnostico_banco_2'] = ''

        diagnostico_activo = cleaned.get('diagnostico_inmediato') == 'si'
        diagnostico = cleaned.get('valor_diagnostico') or Decimal('0.00')
        if (
            not self.estado_bloqueado_por_salida
            and diagnostico_activo
            and diagnostico > 0
            and cleaned.get('diagnostico_metodo') == 'mixto'
        ):
            monto_1 = cleaned.get('diagnostico_monto_1') or Decimal('0.00')
            monto_2 = cleaned.get('diagnostico_monto_2') or Decimal('0.00')

            if (monto_1 + monto_2) != diagnostico:
                self.add_error(
                    'diagnostico_monto_2',
                    f'La suma del pago mixto debe ser igual al total del diagnóstico: ${diagnostico:.2f}.'
                )

        if estado_administrativo or estado == 'cortesia' or es_finalizacion_negativa_rapida:
            cleaned['abono_anticipo'] = Decimal('0.00')
            cleaned['anticipo_metodo'] = 'efectivo'
            cleaned['anticipo_banco'] = ''
            cleaned['anticipo_banco_otro'] = ''
            cleaned['anticipo_tarjeta_app'] = ''
            cleaned['anticipo_comprobante_url'] = ''
            cleaned['anticipo_monto_1'] = None
            cleaned['anticipo_metodo_1'] = ''
            cleaned['anticipo_banco_1'] = ''
            cleaned['anticipo_monto_2'] = None
            cleaned['anticipo_metodo_2'] = ''
            cleaned['anticipo_banco_2'] = ''
        elif cleaned.get('anticipo_metodo') == 'mixto':
            abono = cleaned.get('abono_anticipo') or Decimal('0.00')
            monto_1 = cleaned.get('anticipo_monto_1') or Decimal('0.00')
            monto_2 = cleaned.get('anticipo_monto_2') or Decimal('0.00')
            # Ventas a domicilio: el mixto cubre también el domicilio (mismo método).
            if abono > 0:
                abono += getattr(self, 'domicilio_en_pago_mixto', None) or Decimal('0.00')

            if abono > 0 and (monto_1 + monto_2) != abono:
                self.add_error(
                    'anticipo_monto_2',
                    f'La suma del pago mixto debe ser igual al total del abono / anticipo: ${abono:.2f}.'
                )

        # Donado no tiene salida ni valor a pagar. Equipo a comprar usa el
        # valor acordado como valor de compra y se sincroniza con Egresos.
        campos_compra = (
            'compra_metodo_pago', 'compra_banco', 'compra_banco_otro',
            'compra_tarjeta_app', 'compra_comprobante_url',
            'compra_monto_1', 'compra_metodo_1', 'compra_banco_1',
            'compra_banco_otro_1', 'compra_tarjeta_app_1', 'compra_monto_2', 'compra_metodo_2',
            'compra_banco_2', 'compra_banco_otro_2', 'compra_tarjeta_app_2',
        )
        if estado == 'donado':
            cleaned['valor_acordado'] = Decimal('0.00')
            for nombre in campos_compra:
                if nombre in cleaned:
                    cleaned[nombre] = None if 'monto' in nombre else ''
        elif estado == 'equipo_a_comprar':
            valor_compra = cleaned.get('valor_acordado') or Decimal('0.00')
            cleaned['compra_metodo_pago'] = cleaned.get('compra_metodo_pago') or 'efectivo'
            if valor_compra <= 0:
                self.add_error('valor_acordado', 'Ingresa el valor a pagar por la compra del equipo.')

            metodo = cleaned.get('compra_metodo_pago') or 'efectivo'
            banco = cleaned.get('compra_banco') or ''
            if metodo == 'transferencia':
                if not banco:
                    self.add_error('compra_banco', 'Indica el banco usado para la compra.')
                if banco == 'otro' and not (cleaned.get('compra_banco_otro') or '').strip():
                    self.add_error('compra_banco_otro', 'Especifica el nombre del banco.')
            elif metodo == 'tarjeta' and not cleaned.get('compra_tarjeta_app'):
                self.add_error('compra_tarjeta_app', 'Selecciona la tarjeta o aplicación usada.')
            elif metodo == 'mixto':
                monto_1 = cleaned.get('compra_monto_1') or Decimal('0.00')
                monto_2 = cleaned.get('compra_monto_2') or Decimal('0.00')
                metodo_1 = cleaned.get('compra_metodo_1') or ''
                metodo_2 = cleaned.get('compra_metodo_2') or ''
                if monto_1 <= 0:
                    self.add_error('compra_monto_1', 'Ingresa el primer monto de la compra.')
                if monto_2 <= 0:
                    self.add_error('compra_monto_2', 'Ingresa el segundo monto de la compra.')
                if not metodo_1:
                    self.add_error('compra_metodo_1', 'Selecciona el primer método.')
                elif metodo_1 == 'mixto':
                    self.add_error('compra_metodo_1', 'Selecciona un método individual para la primera parte.')
                if not metodo_2:
                    self.add_error('compra_metodo_2', 'Selecciona el segundo método.')
                elif metodo_2 == 'mixto':
                    self.add_error('compra_metodo_2', 'Selecciona un método individual para la segunda parte.')
                if metodo_1 == 'transferencia' and not cleaned.get('compra_banco_1'):
                    self.add_error('compra_banco_1', 'Selecciona el banco del primer pago.')
                if metodo_2 == 'transferencia' and not cleaned.get('compra_banco_2'):
                    self.add_error('compra_banco_2', 'Selecciona el banco del segundo pago.')
                if metodo_1 == 'transferencia' and cleaned.get('compra_banco_1') == 'otro' and not cleaned.get('compra_banco_otro_1'):
                    self.add_error('compra_banco_otro_1', 'Especifica el banco del primer pago.')
                if metodo_2 == 'transferencia' and cleaned.get('compra_banco_2') == 'otro' and not cleaned.get('compra_banco_otro_2'):
                    self.add_error('compra_banco_otro_2', 'Especifica el banco del segundo pago.')
                if metodo_1 == 'tarjeta' and not cleaned.get('compra_tarjeta_app_1'):
                    self.add_error('compra_tarjeta_app_1', 'Selecciona la tarjeta o app del primer pago.')
                if metodo_2 == 'tarjeta' and not cleaned.get('compra_tarjeta_app_2'):
                    self.add_error('compra_tarjeta_app_2', 'Selecciona la tarjeta o app del segundo pago.')
                if monto_1 + monto_2 != valor_compra:
                    self.add_error(
                        'compra_monto_2',
                        f'La suma de la compra mixta debe ser igual al valor a pagar: ${valor_compra:.2f}.'
                    )
        else:
            for nombre in campos_compra:
                if nombre in cleaned:
                    cleaned[nombre] = None if 'monto' in nombre else ''
        
            
        return cleaned


# ─────────────────────────────────────────────────────────
# Pagos
# ─────────────────────────────────────────────────────────

class ValorAcordadoPagoForm(forms.Form):
    valor_acordado = forms.CharField(
        required=True,
        label='Valor acordado (USD)',
        widget=forms.TextInput(attrs={
            'class': 'form-input',
            'id': 'id_valor_acordado_pago',
            'placeholder': 'Ej.: 20.00',
            'inputmode': 'decimal',
            'autocomplete': 'off',
        }),
    )

    def clean_valor_acordado(self):
        valor = (self.cleaned_data.get('valor_acordado') or '').strip()
        if not valor:
            raise forms.ValidationError('Ingresa el valor acordado.')

        normalizado = valor.replace(',', '.')
        partes = normalizado.split('.', 1)
        entero = partes[0]
        decimales = partes[1] if len(partes) == 2 else ''
        if (
            normalizado.count('.') > 1
            or not entero
            or not entero.isdigit()
            or (len(partes) == 2 and (not decimales or not decimales.isdigit()))
            or len(decimales) > 2
        ):
            raise forms.ValidationError('Ingresa un monto válido. Ejemplo: 20.00')
        if len(entero.lstrip('0') or '0') > 8:
            raise forms.ValidationError('El valor acordado es demasiado alto.')

        try:
            monto = Decimal(normalizado)
        except InvalidOperation:
            raise forms.ValidationError('Ingresa un monto válido. Ejemplo: 20.00')

        if monto < Decimal('0.00'):
            raise forms.ValidationError('El valor acordado no puede ser negativo.')

        return monto.quantize(Decimal('0.01'))


class RetencionFacturaFormMixin:
    """Retención opcional: solo se guarda con factura Sí y retención Sí.

    El valor con retención (total de la factura) se escribe a mano; no se
    calcula desde el monto.
    """

    def _preparar_campos_retencion(self):
        self.fields['aplica_retencion'].required = False
        self.fields['valor_con_retencion'].required = False

    def _limpiar_retencion(self, cleaned):
        aplica = cleaned.get('aplica_retencion') or 'no'
        if cleaned.get('factura_realizada') != 'si' or aplica != 'si':
            cleaned['aplica_retencion'] = 'no'
            cleaned['valor_con_retencion'] = None
            return

        valor = cleaned.get('valor_con_retencion')
        cleaned['aplica_retencion'] = 'si'
        cleaned['valor_con_retencion'] = valor
        if valor is None or valor <= Decimal('0.00'):
            self.add_error(
                'valor_con_retencion',
                'Ingresa el valor con retención (mayor a $0.00).',
            )


# ─────────────────────────────────────────────────────────
# Abono
# ─────────────────────────────────────────────────────────

class AbonoForm(RetencionFacturaFormMixin, forms.ModelForm):
    METODOS_PAGO_MIXTO = [
        (codigo, etiqueta)
        for codigo, etiqueta in Abono.METODOS_PAGO
        if codigo != 'mixto'
    ]
    BANCOS_PAGO_MIXTO = [('', '— Selecciona un banco —'), *Abono.BANCOS]

    abono_monto_1 = forms.DecimalField(
        required=False,
        min_value=Decimal('0.01'),
        max_digits=10,
        decimal_places=2,
        label='Monto 1 (USD)',
        widget=forms.NumberInput(attrs={
            'class': 'form-input', 'step': '0.01', 'min': '0.01',
            'id': 'abono_monto_1',
        }),
    )
    abono_metodo_1 = forms.ChoiceField(
        required=False,
        choices=METODOS_PAGO_MIXTO,
        label='Método de pago 1',
        widget=forms.Select(attrs={'class': 'form-input', 'id': 'abono_metodo_1'}),
    )
    abono_banco_1 = forms.ChoiceField(
        required=False,
        choices=BANCOS_PAGO_MIXTO,
        label='Banco 1',
        widget=forms.Select(attrs={'class': 'form-input', 'id': 'abono_banco_1'}),
    )
    abono_monto_2 = forms.DecimalField(
        required=False,
        min_value=Decimal('0.01'),
        max_digits=10,
        decimal_places=2,
        label='Monto 2 (USD)',
        widget=forms.NumberInput(attrs={
            'class': 'form-input', 'step': '0.01', 'min': '0.01',
            'id': 'abono_monto_2',
        }),
    )
    abono_metodo_2 = forms.ChoiceField(
        required=False,
        choices=METODOS_PAGO_MIXTO,
        label='Método de pago 2',
        widget=forms.Select(attrs={'class': 'form-input', 'id': 'abono_metodo_2'}),
    )
    abono_banco_2 = forms.ChoiceField(
        required=False,
        choices=BANCOS_PAGO_MIXTO,
        label='Banco 2',
        widget=forms.Select(attrs={'class': 'form-input', 'id': 'abono_banco_2'}),
    )

    # «Poner yo mismo un valor de bodegaje»: solo existe en el formulario.
    # Se guarda como bodegaje aplicado ('si') con el valor escrito, así
    # recibos, PDF, correos y reportes muestran lo que realmente se cobró.
    BODEGAJE_PERSONALIZADO = 'pe'
    bodegaje_monto_personalizado = forms.DecimalField(
        required=False,
        min_value=Decimal('0.01'),
        max_digits=10,
        decimal_places=2,
        label='Valor de bodegaje a cobrar (USD)',
        widget=forms.NumberInput(attrs={
            'class': 'form-input', 'step': '0.01', 'min': '0.01',
            'inputmode': 'decimal', 'placeholder': 'Ej.: 20.00',
            'id': 'id_bodegaje_monto_personalizado',
        }),
    )

    class Meta:
        model = Abono
        fields = [
            'fecha', 'monto', 'metodo',
            'abono_monto_1', 'abono_metodo_1', 'abono_banco_1',
            'abono_monto_2', 'abono_metodo_2', 'abono_banco_2',
            'banco', 'banco_otro', 'tarjeta_app', 'comprobante_url',
            'numero_recibo', 'observaciones',
            # Factura
            'factura_realizada',
            'factura_nombres',
            'factura_cedula', 'factura_correo',
            'aplica_retencion', 'valor_con_retencion',
            # Bodegaje
            'bodegaje_decision', 'bodegaje_monto_aplicado',
        ]
        widgets = {
            'fecha': forms.DateInput(
                attrs={'class': 'form-input', 'type': 'date'},
                format='%Y-%m-%d',
            ),
            'monto': forms.NumberInput(attrs={
                'class': 'form-input', 'step': '0.01', 'min': '0.01',
                'id': 'id_monto',
            }),
            'metodo': forms.Select(attrs={'class': 'form-input', 'id': 'id_metodo'}),
            'banco': forms.Select(attrs={'class': 'form-input', 'id': 'id_banco'}),
            'banco_otro': forms.TextInput(attrs={
                'class': 'form-input', 'id': 'id_banco_otro',
                'placeholder': 'Escribe el nombre del banco',
            }),
            'tarjeta_app': forms.Select(attrs={
                'class': 'form-input', 'id': 'id_tarjeta_app',
            }),
            'comprobante_url': forms.URLInput(attrs={
                'class': 'form-input', 'id': 'id_comprobante_url',
                'placeholder': 'https://... (Drive, WhatsApp, etc.)',
            }),
            'numero_recibo': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Se genera automáticamente si lo dejas vacío',
            }),
            'observaciones': forms.Textarea(attrs={'class': 'form-input', 'rows': 2}),
            # Factura
            'factura_realizada': forms.Select(attrs={
                'class': 'form-input', 'id': 'id_factura_realizada',
            }),
            'factura_nombres': forms.TextInput(attrs={
                'class': 'form-input', 'id': 'id_factura_nombres',
                'placeholder': 'Nombres del titular de factura',
            }),
            'factura_cedula': forms.TextInput(attrs={
                'class': 'form-input', 'id': 'id_factura_cedula',
                'pattern': '[0-9]+',
                'title': 'Por favor ingrese solo números.',
                'oninvalid': 'this.setCustomValidity("Por favor ingrese solo valores numéricos para Cédula o RUC.")',
                'oninput': 'this.setCustomValidity("")',
                'placeholder': 'Cédula / RUC',
            }),
            'factura_correo': forms.EmailInput(attrs={
                'class': 'form-input', 'id': 'id_factura_correo',
                'title': 'Por favor ingrese un correo válido.',
                'oninvalid': 'this.setCustomValidity("Por favor incluya un signo @ y el dominio en la dirección de correo.")',
                'oninput': 'this.setCustomValidity("")',
                'placeholder': 'correo@ejemplo.com',
            }),
            # Bodegaje
            'bodegaje_decision': forms.Select(attrs={
                'class': 'form-input', 'id': 'id_bodegaje_decision',
            }),
            'bodegaje_monto_aplicado': forms.HiddenInput(attrs={
                'id': 'id_bodegaje_monto_aplicado',
            }),
        }

    def __init__(self, *args, **kwargs):
        # `ingreso` se pasa desde la vista para que el form sepa si hay bodegaje pendiente
        self.ingreso = kwargs.pop('ingreso', None)
        super().__init__(*args, **kwargs)

        # bodegaje_monto_aplicado es un campo oculto: nunca lo escribe el usuario,
        # se rellena automáticamente en clean() según la decisión.
        self.fields['bodegaje_monto_aplicado'].required = False
        self._preparar_campos_retencion()

        # Placeholder para el select de bancos (sólo se muestra si método=transferencia)
        self.fields['banco'].choices = [
            ('', '— Selecciona un banco —')
        ] + list(self.fields['banco'].choices)[1:]  # quitar el blank default

        # Campo histórico: ya no se muestra como método de pago independiente.
        self.fields['tarjeta_app'].choices = [
            ('', '— Selecciona una opción —')
        ] + list(self.fields['tarjeta_app'].choices)[1:]

        # ¿Hay bodegaje que el usuario pueda decidir cobrar/perdonar?
        # Solo si está PENDIENTE (acumulando al vuelo). Si ya se cerró
        # (cliente retiró o se decidió en un abono previo), no se vuelve a
        # ofrecer aquí para evitar inconsistencias: para reabrir esa decisión
        # se usa el botón de "deshacer retiro" en la lista de salidas.
        bodegaje_pend = Decimal('0.00')
        if self.ingreso is not None:
            try:
                bodegaje_pend = Decimal(self.ingreso.bodegaje_pendiente or 0)
            except Exception:
                bodegaje_pend = Decimal('0.00')

        if bodegaje_pend <= 0:
            # No hay bodegaje pendiente: dejar solo "No aplica" para no confundir.
            self.fields['bodegaje_decision'].choices = [
                ('na', 'No aplica (sin bodegaje pendiente)'),
            ]
            self.fields['bodegaje_decision'].initial = 'na'
        else:
            # Hay bodegaje pendiente: mostrar solo las dos opciones reales y obligar a decidir.
            self.fields['bodegaje_decision'].choices = [
                ('', '— Selecciona una opción —'),
                ('si', 'Sí — aplicar bodegaje (sumar al monto)'),
                (self.BODEGAJE_PERSONALIZADO, 'Poner yo mismo un valor de bodegaje'),
                ('no', 'No — perdonar bodegaje'),
            ]
            self.fields['bodegaje_decision'].required = True

        # Guardamos el monto de bodegaje que se mostró en el formulario.
        # Esto sirve para que, si el usuario eligió "Sí" pero el bodegaje
        # ya quedó cerrado/congelado entre que abrió y envió el formulario,
        # se respete su decisión y se cobre el monto correcto igualmente.
        self._bodegaje_pend_inicial = bodegaje_pend

        # Al editar un abono que ya cobró o perdonó el bodegaje, esa decisión
        # se conserva tal cual: antes se borraba y el saldo quedaba mal.
        self._bodegaje_ya_decidido = None
        decision_previa = self.instance.bodegaje_decision if self.instance.pk else ''
        if decision_previa in ('si', 'no') and bodegaje_pend <= 0:
            self._bodegaje_ya_decidido = (
                decision_previa,
                self.instance.bodegaje_monto_aplicado or Decimal('0.00'),
            )
            self.fields['bodegaje_decision'].choices = [
                (decision_previa, dict(Abono.BODEGAJE_DECISION)[decision_previa]),
            ]
            self.fields['bodegaje_decision'].initial = decision_previa
            self.fields['bodegaje_decision'].disabled = True

    def clean(self):
        cleaned = super().clean()
        metodo = cleaned.get('metodo')
        banco = cleaned.get('banco')
        banco_otro = (cleaned.get('banco_otro') or '').strip()
        tarjeta_app = cleaned.get('tarjeta_app')
        comprobante_url = (cleaned.get('comprobante_url') or '').strip()

        # ── Validación: si es transferencia, banco obligatorio (comprobante es opcional) ──
        if metodo == 'transferencia':
            if not banco:
                self.add_error('banco', 'Indica el banco usado para la transferencia.')
            if banco == 'otro' and not banco_otro:
                self.add_error('banco_otro', 'Escribe el nombre del banco.')
            # comprobante_url es opcional — no se valida
            # Limpiar tarjeta_app: las apps externas ya no son método del formulario.
            cleaned['tarjeta_app'] = ''

        # ── Tarjeta: solicita la aplicación (Payphone/Deuna) ──
        elif metodo == 'tarjeta':
            # Limpiar campos de transferencia
            cleaned['banco'] = ''
            cleaned['banco_otro'] = ''
            cleaned['comprobante_url'] = ''
            if not tarjeta_app:
                self.add_error('tarjeta_app', 'Selecciona la aplicación o tarjeta usada para el pago.')

        # ── Efectivo: limpiar todo lo demás ──
        elif metodo == 'efectivo':
            cleaned['banco'] = ''
            cleaned['banco_otro'] = ''
            cleaned['comprobante_url'] = ''
            cleaned['tarjeta_app'] = ''

        # ── Pago mixto: las dos partes son obligatorias y deben sumar
        # exactamente el monto total que el usuario decidió abonar. ──
        elif metodo == 'mixto':
            cleaned['banco'] = ''
            cleaned['banco_otro'] = ''
            cleaned['comprobante_url'] = ''
            cleaned['tarjeta_app'] = ''

            monto_total = cleaned.get('monto')
            monto_1 = cleaned.get('abono_monto_1')
            monto_2 = cleaned.get('abono_monto_2')
            metodo_1 = cleaned.get('abono_metodo_1')
            metodo_2 = cleaned.get('abono_metodo_2')

            if monto_1 is None:
                self.add_error('abono_monto_1', 'Ingresa el valor de la primera parte.')
            if monto_2 is None:
                self.add_error('abono_monto_2', 'Ingresa el valor de la segunda parte.')
            if not metodo_1:
                self.add_error('abono_metodo_1', 'Selecciona el primer método de pago.')
            if not metodo_2:
                self.add_error('abono_metodo_2', 'Selecciona el segundo método de pago.')

            if metodo_1 == 'transferencia' and not cleaned.get('abono_banco_1'):
                self.add_error('abono_banco_1', 'Selecciona el banco del primer pago.')
            if metodo_2 == 'transferencia' and not cleaned.get('abono_banco_2'):
                self.add_error('abono_banco_2', 'Selecciona el banco del segundo pago.')

            if (
                monto_total is not None
                and monto_1 is not None
                and monto_2 is not None
                and monto_1 + monto_2 != monto_total
            ):
                self.add_error(
                    'abono_monto_2',
                    f'La suma de las dos partes debe ser exactamente ${monto_total:.2f}.',
                )
        else:
            cleaned['abono_monto_1'] = None
            cleaned['abono_metodo_1'] = ''
            cleaned['abono_banco_1'] = ''
            cleaned['abono_monto_2'] = None
            cleaned['abono_metodo_2'] = ''
            cleaned['abono_banco_2'] = ''

        # ── Validación: factura realizada = Sí → datos obligatorios ──
        factura_realizada = cleaned.get('factura_realizada')
        if factura_realizada == 'si':
            for campo, etiqueta in [
                ('factura_nombres', 'Nombres'),
                ('factura_cedula', 'Número de cédula / RUC'),
                ('factura_correo', 'Correo electrónico'),
            ]:
                valor = (cleaned.get(campo) or '').strip() if isinstance(cleaned.get(campo), str) else cleaned.get(campo)
                if not valor:
                    self.add_error(campo, f'{etiqueta} es obligatorio si la factura fue realizada.')
        else:
            cleaned['factura_nombres'] = ''
            cleaned['factura_cedula'] = ''
            cleaned['factura_correo'] = ''

        # ── Retención: valor escrito a mano ──
        self._limpiar_retencion(cleaned)

        # ── Validación: bodegaje ──
        if self._bodegaje_ya_decidido:
            cleaned['bodegaje_decision'], cleaned['bodegaje_monto_aplicado'] = self._bodegaje_ya_decidido
            return cleaned

        bodegaje_pend = Decimal('0.00')
        if self.ingreso is not None:
            try:
                bodegaje_pend = Decimal(self.ingreso.bodegaje_pendiente or 0)
            except Exception:
                bodegaje_pend = Decimal('0.00')

        # Monto de bodegaje que se mostró al usuario cuando abrió el formulario.
        # Puede ser > 0 aunque ahora bodegaje_pend sea 0 (p. ej. si el equipo
        # ya fue marcado como retirado mientras el formulario estaba abierto).
        bodegaje_mostrado = getattr(self, '_bodegaje_pend_inicial', Decimal('0.00')) or Decimal('0.00')

        decision = cleaned.get('bodegaje_decision')
        if decision == 'si':
            # El usuario decidió COBRAR el bodegaje: respetamos su decisión.
            # Usamos el monto pendiente actual y, si ya es 0 (caso cerrado),
            # caemos al monto que se le mostró en el formulario.
            monto_bod = bodegaje_pend if bodegaje_pend > 0 else bodegaje_mostrado
            cleaned['bodegaje_decision'] = 'si'
            cleaned['bodegaje_monto_aplicado'] = monto_bod
        elif decision == self.BODEGAJE_PERSONALIZADO:
            # Se cobra el valor que escribió el usuario en lugar del acumulado.
            monto_personalizado = cleaned.get('bodegaje_monto_personalizado')
            if monto_personalizado is None and 'bodegaje_monto_personalizado' not in self.errors:
                self.add_error(
                    'bodegaje_monto_personalizado',
                    'Escribe el valor de bodegaje que deseas cobrar.',
                )
            cleaned['bodegaje_decision'] = 'si'
            cleaned['bodegaje_monto_aplicado'] = monto_personalizado or Decimal('0.00')
        elif decision == 'no':
            # Perdonar explícitamente.
            cleaned['bodegaje_decision'] = 'no'
            cleaned['bodegaje_monto_aplicado'] = Decimal('0.00')
        elif bodegaje_pend > 0:
            # Hay bodegaje pendiente pero no se eligió ninguna opción → error.
            self.add_error(
                'bodegaje_decision',
                'Indica si se aplica o se perdona el bodegaje acumulado.'
            )
        else:
            # No hay bodegaje pendiente y no se decidió nada → no aplica.
            cleaned['bodegaje_decision'] = 'na'
            cleaned['bodegaje_monto_aplicado'] = Decimal('0.00')

        return cleaned


class CobroBodegajeForm(forms.Form):
    """Valida el pago de bodegaje capturado en el modal de salida física."""

    METODOS_INDIVIDUALES = [
        (codigo, etiqueta)
        for codigo, etiqueta in Abono.METODOS_PAGO
        if codigo != 'mixto'
    ]
    BANCOS = [('', '— Selecciona un banco —'), *Abono.BANCOS]
    TARJETAS_APPS = [('', '— Selecciona una opción —'), *Abono.TARJETAS_APPS]

    pago_bod_metodo = forms.ChoiceField(choices=Abono.METODOS_PAGO)
    pago_bod_banco = forms.ChoiceField(choices=BANCOS, required=False)
    pago_bod_banco_otro = forms.CharField(max_length=100, required=False)
    pago_bod_tarjeta_app = forms.ChoiceField(choices=TARJETAS_APPS, required=False)
    pago_bod_comprobante_url = forms.URLField(required=False)

    pago_bod_monto_1 = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal('0.01'), required=False,
    )
    pago_bod_metodo_1 = forms.ChoiceField(choices=METODOS_INDIVIDUALES, required=False)
    pago_bod_banco_1 = forms.ChoiceField(choices=BANCOS, required=False)
    pago_bod_banco_otro_1 = forms.CharField(max_length=100, required=False)
    pago_bod_tarjeta_app_1 = forms.ChoiceField(choices=TARJETAS_APPS, required=False)
    pago_bod_comprobante_url_1 = forms.URLField(required=False)

    pago_bod_monto_2 = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal('0.01'), required=False,
    )
    pago_bod_metodo_2 = forms.ChoiceField(choices=METODOS_INDIVIDUALES, required=False)
    pago_bod_banco_2 = forms.ChoiceField(choices=BANCOS, required=False)
    pago_bod_banco_otro_2 = forms.CharField(max_length=100, required=False)
    pago_bod_tarjeta_app_2 = forms.ChoiceField(choices=TARJETAS_APPS, required=False)
    pago_bod_comprobante_url_2 = forms.URLField(required=False)

    def __init__(self, *args, monto_esperado, **kwargs):
        super().__init__(*args, **kwargs)
        self.monto_esperado = Decimal(monto_esperado or 0).quantize(Decimal('0.01'))

    def _validar_detalle(self, cleaned, sufijo=''):
        metodo = cleaned.get(f'pago_bod_metodo{sufijo}')
        banco = cleaned.get(f'pago_bod_banco{sufijo}')
        banco_otro = (cleaned.get(f'pago_bod_banco_otro{sufijo}') or '').strip()
        tarjeta_app = cleaned.get(f'pago_bod_tarjeta_app{sufijo}')

        if metodo == 'transferencia':
            if not banco:
                self.add_error(
                    f'pago_bod_banco{sufijo}',
                    'Selecciona el banco de la transferencia.',
                )
            elif banco == 'otro' and not banco_otro:
                self.add_error(
                    f'pago_bod_banco_otro{sufijo}',
                    'Escribe el nombre del banco.',
                )
        elif metodo == 'tarjeta' and not tarjeta_app:
            self.add_error(
                f'pago_bod_tarjeta_app{sufijo}',
                'Selecciona la tarjeta o aplicación usada.',
            )

    def clean(self):
        cleaned = super().clean()
        metodo = cleaned.get('pago_bod_metodo')

        if metodo != 'mixto':
            self._validar_detalle(cleaned)
            return cleaned

        monto_1 = cleaned.get('pago_bod_monto_1')
        monto_2 = cleaned.get('pago_bod_monto_2')
        metodo_1 = cleaned.get('pago_bod_metodo_1')
        metodo_2 = cleaned.get('pago_bod_metodo_2')

        if monto_1 is None:
            self.add_error('pago_bod_monto_1', 'Ingresa el primer monto.')
        if monto_2 is None:
            self.add_error('pago_bod_monto_2', 'Ingresa el segundo monto.')
        if not metodo_1:
            self.add_error('pago_bod_metodo_1', 'Selecciona el primer método.')
        if not metodo_2:
            self.add_error('pago_bod_metodo_2', 'Selecciona el segundo método.')
        if metodo_1 and metodo_2 and metodo_1 == metodo_2:
            self.add_error(
                'pago_bod_metodo_2',
                'El segundo método debe ser diferente para registrar un pago mixto.',
            )
        if monto_1 is not None and monto_2 is not None:
            total = (monto_1 + monto_2).quantize(Decimal('0.01'))
            if total != self.monto_esperado:
                self.add_error(
                    'pago_bod_monto_2',
                    f'Las dos partes deben sumar exactamente ${self.monto_esperado:.2f}.',
                )

        if metodo_1:
            self._validar_detalle(cleaned, '_1')
        if metodo_2:
            self._validar_detalle(cleaned, '_2')
        return cleaned


# ─────────────────────────────────────────────────────────
# Salida de equipo
# ─────────────────────────────────────────────────────────

class BancoRepuestosMixin:
    """Banco de la transferencia del repuesto del técnico: obligatorio solo con
    transferencia, y con «Otro banco» se escribe su nombre."""

    def _clean_banco_repuestos(self, cleaned, sufijo=''):
        """`sufijo` es el del repuesto: '' el primero, '_2'… '_5' los demás."""
        campo_banco, campo_otro = f'banco_repuestos{sufijo}', f'banco_otro_repuestos{sufijo}'
        if cleaned.get(f'forma_pago_repuestos{sufijo}') != 'transferencia':
            cleaned[campo_banco] = ''
            cleaned[campo_otro] = ''
            return
        banco = cleaned.get(campo_banco)
        otro = (cleaned.get(campo_otro) or '').strip()
        if not banco and campo_banco not in self.errors:
            self.add_error(campo_banco, 'Elige de qué banco fue la transferencia del repuesto.')
        if banco == 'otro':
            cleaned[campo_otro] = otro
            if not otro and campo_otro not in self.errors:
                self.add_error(campo_otro, 'Escribe el nombre del banco.')
        else:
            cleaned[campo_otro] = ''


class SalidaEquipoForm(BancoRepuestosMixin, RetencionFacturaFormMixin, forms.ModelForm):
    ESTADOS_REVISION_PENDIENTE = ('cliente_no_acepta', 'no_reparable')
    ESTADO_REVISION = 'revision'
    MENSAJE_REPORTE = 'Escribe el reporte del técnico: qué se le realizó al equipo.'
    # En Revisión el valor adicional es opcional y se suma al valor acordado.
    ESTADOS_COBRO_ADICIONAL = ('pendiente_retiro', *ESTADOS_REVISION_PENDIENTE, ESTADO_REVISION)
    # «Cliente no quiso reparar» (directo o como subcategoría de Revisión):
    # hay que elegir Sí o No en el valor adicional; con Sí se sugieren $5.
    ESTADO_NO_QUISO = 'cliente_no_acepta'
    VALOR_ADICIONAL_NO_QUISO = Decimal('5.00')
    MOTIVO_ADICIONAL_NO_QUISO = 'Cliente no quiso reparar'
    # Equipo a domicilio: «domicilio:reparado», «domicilio:no_reparable», …
    ESTADO_DOMICILIO = 'domicilio'
    GRUPO_DOMICILIO = '🏠 A domicilio'
    GRUPO_OFICINA = '🏢 Equipo llevarlo a la oficina'

    pago_domicilio = forms.ChoiceField(
        choices=[('ahora', 'Pago ahora'), ('despues', 'Pago después')],
        required=False,
        widget=forms.RadioSelect,
        label='¿Cuándo paga el cliente?',
    )
    valor_domicilio_cobro = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal('0.00'),
        required=False,
        label='Valor a domicilio a pagar (USD)',
        widget=forms.NumberInput(attrs={
            'class': 'form-input', 'step': '0.01', 'min': '0', 'inputmode': 'decimal',
        }),
    )

    reporte_tecnico = forms.CharField(
        widget=forms.Textarea(attrs={
            'class': 'form-input', 'rows': 3,
            'placeholder': '(Se completa luego, durante o después del diagnóstico)',
        }),
        required=False,
        label='Reporte del técnico (lo que se le realizó al equipo)',
        help_text='(Se completa aquí al registrar la salida)'
    )
    asesora_notificacion = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        widget=forms.Select(attrs={'class': 'form-input'}),
        label='Notificar a asesora',
        empty_label='— Selecciona una asesora —',
    )
    mensaje_notificacion = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={
            'class': 'form-input',
            'rows': 2,
            'placeholder': 'Detalle breve para la asesora (opcional)',
        }),
        label='Mensaje para la asesora',
    )
    asesora_factura = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        widget=forms.Select(attrs={'class': 'form-input', 'id': 'id_asesora_factura'}),
        label='Notificar a la asesora',
        empty_label='— Selecciona la asesora —',
    )

    class Meta:
        model = SalidaEquipo
        fields = [
            'fecha_salida', 'estado_reparacion', 'tecnico_reparo',
            'observaciones',
            'valor_acordado_revision',
            'aplica_valor_acordado_adicional',
            'valor_acordado_adicional',
            'motivo_valor_acordado_adicional',
            'valor_final_cobrado', 'metodo_pago_final', 'numero_recibo',
            'banco', 'banco_otro', 'tarjeta_app', 'comprobante_url',
            'monto_1', 'metodo_1', 'banco_1',
            'monto_2', 'metodo_2', 'banco_2',
            'factura_realizada', 'factura_nombres',
            'factura_cedula', 'factura_correo',
            'aplica_retencion', 'valor_con_retencion',
            'uso_repuestos', 'detalle_repuestos', 'costo_repuestos', 'forma_pago_repuestos',
            'banco_repuestos', 'banco_otro_repuestos',
        ]
        widgets = {
            'fecha_salida': forms.DateInput(attrs={'class': 'form-input', 'type': 'date'}, format='%Y-%m-%d'),
            'estado_reparacion': forms.Select(attrs={'class': 'form-input'}),
            'tecnico_reparo': forms.Select(attrs={'class': 'form-input'}),
            'detalle_repuestos': forms.TextInput(attrs={
                'class': 'form-input', 'maxlength': '200', 'placeholder': 'Ej.: Cabezal Epson L3150',
            }),
            'costo_repuestos': forms.NumberInput(attrs={
                'class': 'form-input', 'step': '0.01', 'min': '0.01',
                'inputmode': 'decimal', 'placeholder': 'Ej.: 55.00',
            }),
            'banco_repuestos': forms.Select(attrs={'class': 'form-input'}),
            'banco_otro_repuestos': forms.TextInput(attrs={
                'class': 'form-input', 'maxlength': '100', 'placeholder': 'Nombre del banco',
            }),
            'numero_recibo': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Se genera automáticamente si lo dejas vacío',
            }),
            'observaciones': forms.Textarea(attrs={
                'class': 'form-input', 'rows': 3,
                'placeholder': 'Opcional. Solo si necesitas anotar algo del cierre.',
            }),
            'valor_final_cobrado': forms.NumberInput(attrs={
                'class': 'form-input', 'step': '0.01', 'min': '0',
            }),
            'valor_acordado_revision': forms.NumberInput(attrs={
                'class': 'form-input',
                'step': '0.01',
                'min': '0',
                'placeholder': 'Ej.: 20.00',
            }),
            'aplica_valor_acordado_adicional': forms.Select(attrs={
                'class': 'form-input',
            }),
            'valor_acordado_adicional': forms.NumberInput(attrs={
                'class': 'form-input',
                'step': '0.01',
                'placeholder': 'Ej.: 0.10',
                'inputmode': 'decimal',
            }),
            'motivo_valor_acordado_adicional': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Ej.: Repuesto adicional autorizado por el cliente',
                'maxlength': '500',
            }),
            'metodo_pago_final': forms.Select(attrs={'class': 'form-input'}),
            'banco': forms.Select(attrs={'class': 'form-input', 'id': 'id_banco'}),
            'banco_otro': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Especificar...', 'id': 'id_banco_otro'}),
            'tarjeta_app': forms.Select(attrs={'class': 'form-input', 'id': 'id_tarjeta_app'}),
            'comprobante_url': forms.URLInput(attrs={'class': 'form-input', 'placeholder': 'https://...', 'id': 'id_comprobante_url'}),
            'monto_1': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0', 'id': 'id_monto_1'}),
            'metodo_1': forms.Select(attrs={'class': 'form-input', 'id': 'id_metodo_1'}),
            'banco_1': forms.Select(attrs={'class': 'form-input', 'id': 'id_banco_1'}),
            'monto_2': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0', 'id': 'id_monto_2'}),
            'metodo_2': forms.Select(attrs={'class': 'form-input', 'id': 'id_metodo_2'}),
            'banco_2': forms.Select(attrs={'class': 'form-input', 'id': 'id_banco_2'}),
            'factura_realizada': forms.Select(attrs={'class': 'form-input'}),
            'factura_nombres': forms.TextInput(attrs={'class': 'form-input'}),
            'factura_cedula': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Cédula / RUC',
                'pattern': '[0-9]+',
                'title': 'Por favor ingrese solo números.',
                'oninvalid': 'this.setCustomValidity("Por favor ingrese solo valores numéricos para Cédula o RUC.")',
                'oninput': 'this.setCustomValidity("")',
            }),
            'factura_correo': forms.EmailInput(attrs={
                'class': 'form-input',
                'placeholder': 'Correo electrónico',
                'title': 'Por favor ingrese un correo válido.',
                'oninvalid': 'this.setCustomValidity("Por favor incluya un signo @ y el dominio en la dirección de correo.")',
                'oninput': 'this.setCustomValidity("")',
            }),
        }

    def __init__(self, *args, **kwargs):
        self.permitir_resultados_negativos = kwargs.pop(
            'permitir_resultados_negativos',
            False,
        )
        # Solo el formulario de Finalizar equipo ofrece los estados a domicilio.
        permitir_estados_domicilio = kwargs.pop('estados_domicilio', False)
        # Finalizar / Editar finalización: con factura Sí se elige la asesora
        # a la que se avisa para realizar la factura (obligatorio).
        self.pedir_asesora_factura = kwargs.pop('pedir_asesora_factura', False)
        # Finalizar / Editar finalización: pregunta obligatoria de repuestos.
        # Las otras vías (finalización rápida, hoja móvil, EconoBot) no la piden.
        self.pedir_repuestos = kwargs.pop('pedir_repuestos', False)
        # Finalizar, Editar finalización y finalización rápida: el reporte del
        # técnico es obligatorio.
        pedir_reporte = kwargs.pop('pedir_reporte', False)
        super().__init__(*args, **kwargs)
        self._preparar_reporte(pedir_reporte)
        self._preparar_repuestos()
        self._domicilio_elegido = ''
        self._era_domicilio = bool(self.instance and self.instance.finalizado_a_domicilio)
        self.es_domicilio = permitir_estados_domicilio and self._ingreso_a_domicilio()
        self.notificacion_asesora_tipo = None
        self.notificacion_asesora_valor = Decimal('0.00')
        self.notificacion_asesora_mensaje_default = ''
        self.fields['aplica_valor_acordado_adicional'].required = False
        self.fields['valor_acordado_adicional'].required = False
        self._subestado_revision_elegido = ''
        self._preparar_campos_retencion()
        self.fields['aplica_valor_acordado_adicional'].choices = [
            ('', '— Elige Sí o No —'),
            ('no', 'No'),
            ('si', 'Sí'),
        ]
        metodos_pago_reales = {'efectivo', 'transferencia', 'tarjeta'}
        self.fields['metodo_1'].choices = [
            choice
            for choice in self.fields['metodo_1'].choices
            if choice[0] in metodos_pago_reales
        ]
        self.fields['metodo_2'].choices = [
            choice
            for choice in self.fields['metodo_2'].choices
            if choice[0] in metodos_pago_reales
        ]
        if not self.is_bound and not (self.instance and self.instance.pk):
            self.initial['aplica_valor_acordado_adicional'] = 'no'

        if self.instance and hasattr(self.instance, 'ingreso') and self.instance.ingreso:
            self.fields['reporte_tecnico'].initial = self.instance.ingreso.reporte_tecnico
            if self.instance.pk:
                if self.instance.estado_reparacion == 'garantia_fallos_adicionales':
                    self.initial['valor_final_cobrado'] = self.instance.ingreso.valor_acordado or Decimal('0.00')
                    self.initial['metodo_pago_final'] = 'sin_pago'
                    notificacion = (
                        self.instance.notificaciones_asesora
                        .filter(tipo=NotificacionAsesora.TIPO_FALLOS_ADICIONALES)
                        .select_related('asesora')
                        .first()
                    )
                else:
                    notificacion = (
                        self.instance.notificaciones_asesora
                        .filter(tipo__in=[
                            NotificacionAsesora.TIPO_REVISION_PENDIENTE,
                            NotificacionAsesora.TIPO_SALDO_RETIRO,
                            NotificacionAsesora.TIPO_COBRO_ADICIONAL,
                        ])
                        .select_related('asesora')
                        .first()
                    )
                    if (
                        notificacion
                        and self.instance.estado_reparacion in self.ESTADOS_REVISION_PENDIENTE
                        and notificacion.tipo == NotificacionAsesora.TIPO_REVISION_PENDIENTE
                    ):
                        self.initial['valor_final_cobrado'] = notificacion.valor_acordado
                        self.initial['metodo_pago_final'] = 'sin_pago'
                    elif (
                        notificacion
                        and self.instance.estado_reparacion == self.ESTADO_REVISION
                        and notificacion.tipo == NotificacionAsesora.TIPO_REVISION_PENDIENTE
                        and not self.instance.valor_acordado_revision
                    ):
                        self.initial['valor_acordado_revision'] = notificacion.valor_acordado
                if notificacion:
                    self.initial['asesora_notificacion'] = notificacion.asesora_id
                    self.initial['mensaje_notificacion'] = notificacion.mensaje

        # ── Técnico que reparó: OBLIGATORIO ──────────────────────────
        # El responsable de la reparación se declara aquí, en la salida.
        # Solo usuarios activos pertenecientes al grupo Tecnicos.
        tecnicos_qs = _queryset_tecnicos()
        # Si por configuración no hay grupos aún, no dejamos la lista vacía.
        if not tecnicos_qs.exists():
            tecnicos_qs = User.objects.filter(is_active=True).order_by('first_name', 'username')
        self.fields['tecnico_reparo'].queryset = tecnicos_qs
        self.fields['tecnico_reparo'].label_from_instance = (
            lambda u: (
                f'{u.first_name} {u.last_name}'.strip()
                or u.username
            )
        )
        self.fields['tecnico_reparo'].required = True
        self.fields['tecnico_reparo'].label = 'Técnico que reparó el equipo'
        self.fields['tecnico_reparo'].empty_label = '— Selecciona el técnico —'
        self.fields['asesora_notificacion'].queryset = _queryset_asesores()
        self.fields['asesora_notificacion'].label_from_instance = (
            lambda u: (
                f'{u.first_name} {u.last_name}'.strip()
                or u.username
            )
        )
        if self.pedir_asesora_factura:
            self.fields['asesora_factura'].queryset = _queryset_asesores()
            self.fields['asesora_factura'].label_from_instance = (
                self.fields['asesora_notificacion'].label_from_instance
            )
            if self.instance and self.instance.pk and self.instance.factura_asesora_id:
                self.initial.setdefault('asesora_factura', self.instance.factura_asesora_id)
        else:
            del self.fields['asesora_factura']

        choices = list(self.fields['estado_reparacion'].choices)
        
        # Ocultar la opción de chatarrización del formulario normal.
        if not (self.instance and self.instance.pk and self.instance.estado_reparacion == 'chatarrerizacion'):
            choices = [c for c in choices if c[0] != 'chatarrerizacion']

        # Ocultar la opción 'retirado' del formulario normal (se maneja aparte para bodegaje)
        if not (self.instance and self.instance.pk and self.instance.estado_reparacion == 'retirado'):
            choices = [c for c in choices if c[0] != 'retirado']
            
        # Validar si el ingreso es o no es de garantía
        if self.instance and hasattr(self.instance, 'ingreso') and self.instance.ingreso:
            es_garantia = (self.instance.ingreso.estado == 'garantia' or 
                           self.instance.ingreso.equipo_garantia or 
                           self.instance.ingreso.equipo_garantia_manual)
            
            if es_garantia:
                # Si el ingreso ES por garantía, permitir garantía normal o garantía con valor adicional.
                choices = [
                    c for c in choices
                    if c[0] in ('garantia', 'garantia_fallos_adicionales')
                ]
            else:
                # Si el ingreso NO ES por garantía, ocultar la opción de salida por garantía
                choices = [
                    c for c in choices
                    if c[0] not in ('garantia', 'garantia_fallos_adicionales', 'cortesia')
                ]

        # Estos resultados se registran al crear el ingreso. El formulario
        # independiente de finalización solo conserva el valor histórico al
        # editar una salida negativa ya existente.
        if not self.permitir_resultados_negativos:
            estado_negativo_existente = (
                self.instance.estado_reparacion
                if self.instance
                and self.instance.pk
                and self.instance.estado_reparacion in self.ESTADOS_REVISION_PENDIENTE
                else ''
            )
            choices = [
                choice
                for choice in choices
                if (
                    choice[0] not in self.ESTADOS_REVISION_PENDIENTE
                    or choice[0] == estado_negativo_existente
                )
            ]
                
        # Revisión se elige junto con su subcategoría en la misma lista:
        # «revision:equipo_prueba», «revision:no_reparable», …
        self.fields['estado_reparacion'].choices = self._expandir_revision(choices)
        if (
            not self.is_bound
            and self.instance
            and self.instance.pk
            and self.instance.estado_reparacion == self.ESTADO_REVISION
            and self.instance.subestado_revision
        ):
            self.initial['estado_reparacion'] = self._valor_revision(self.instance.subestado_revision)

        if self.es_domicilio:
            self._preparar_estados_domicilio()

        es_cortesia = bool(
            self.instance
            and hasattr(self.instance, 'ingreso')
            and self.instance.ingreso
            and self.instance.ingreso.estado == 'cortesia'
        )
        if es_cortesia:
            self.fields['estado_reparacion'].choices = [
                ('cortesia', 'Equipo de cortesía finalizado'),
            ]
            self.initial['estado_reparacion'] = 'cortesia'
            self.initial['valor_final_cobrado'] = Decimal('0.00')
            self.initial['metodo_pago_final'] = 'cortesia'
            for nombre in (
                'valor_acordado_revision',
                'aplica_valor_acordado_adicional',
                'valor_acordado_adicional',
                'motivo_valor_acordado_adicional',
                'valor_final_cobrado',
                'metodo_pago_final',
                'numero_recibo',
                'banco',
                'banco_otro',
                'tarjeta_app',
                'comprobante_url',
                'monto_1',
                'metodo_1',
                'banco_1',
                'monto_2',
                'metodo_2',
                'banco_2',
                'factura_realizada',
                'factura_nombres',
                'factura_cedula',
                'factura_correo',
                'asesora_notificacion',
                'mensaje_notificacion',
            ):
                self.fields[nombre].required = False

        # Después de la salida física el resultado queda cerrado. Se permite
        # editar datos económicos o administrativos, pero no regresar el equipo
        # a "pendiente de retiro" ni cambiar su resultado desde este formulario.
        # Un cierre a domicilio nunca estuvo en la oficina y sí se puede corregir.
        if (
            self.instance
            and self.instance.pk
            and self.instance.fecha_retiro_real
            and not (self.es_domicilio and self._era_domicilio)
        ):
            estado_cerrado = self.instance.estado_reparacion
            if estado_cerrado == 'pendiente_retiro':
                estado_cerrado = 'retirado'
            etiqueta_cerrada = dict(SalidaEquipo.ESTADO_REPARACION).get(
                estado_cerrado,
                estado_cerrado,
            )
            if estado_cerrado == self.ESTADO_REVISION and self.instance.subestado_revision:
                etiqueta_cerrada = (
                    f'{etiqueta_cerrada} — {self.instance.get_subestado_revision_display()}'
                )
                estado_cerrado = self._valor_revision(self.instance.subestado_revision)
            self.fields['estado_reparacion'].choices = [
                (estado_cerrado, etiqueta_cerrada),
            ]
            self.fields['estado_reparacion'].disabled = True
            self.fields['estado_reparacion'].required = False
            self.fields['estado_reparacion'].help_text = (
                'La salida de la oficina ya fue confirmada. Este estado no cambia '
                'al editar pagos u otros datos.'
            )
            self.initial['estado_reparacion'] = estado_cerrado

    def _ingreso_a_domicilio(self):
        """¿Este cierre usa los estados a domicilio?

        Aplica a ingresos marcados «A domicilio: Sí», salvo cortesía y
        garantía (tienen su propio cierre) y salidas de oficina que ya salieron.
        """
        ingreso = getattr(self.instance, 'ingreso', None) if self.instance else None
        if not ingreso or ingreso.a_domicilio != 'si' or ingreso.estado == 'cortesia':
            return False
        if (
            ingreso.estado == 'garantia'
            or ingreso.equipo_garantia_id
            or ingreso.equipo_garantia_manual
        ):
            return False
        if self.instance.pk and self.instance.fecha_retiro_real and not self._era_domicilio:
            return False
        return True

    def _valor_domicilio(self, clave):
        return f'{self.ESTADO_DOMICILIO}:{clave}'

    @staticmethod
    def _etiqueta_oficina(etiqueta):
        """«⏳ Reparado — pendiente de retiro» → «🏢 Oficina: Reparado — pendiente de retiro»."""
        primero, _separador, resto = str(etiqueta).partition(' ')
        if resto and not primero[:1].isalnum():
            etiqueta = resto
        return f'🏢 Oficina: {etiqueta}'

    def _preparar_estados_domicilio(self):
        """Lista agrupada: estados a domicilio y, aparte, los de la oficina."""
        # «Salió de la oficina» y chatarrización no se eligen aquí. Si el cierre
        # ya era a domicilio, su No se pudo / No quiso reparar es el de domicilio:
        # no se repite como estado de oficina.
        excluidos = {'retirado', 'chatarrerizacion'}
        if self._era_domicilio:
            excluidos |= set(self.ESTADOS_REVISION_PENDIENTE)
        oficina = [
            (valor, self._etiqueta_oficina(etiqueta))
            for valor, etiqueta in self.fields['estado_reparacion'].choices
            if valor and valor not in excluidos
        ]
        domicilio = [
            (self._valor_domicilio(clave), etiqueta)
            for clave, _estado, etiqueta in SalidaEquipo.ESTADOS_DOMICILIO
        ]
        self.fields['estado_reparacion'].choices = [
            ('', '— Elige cómo termina el equipo —'),
            (self.GRUPO_DOMICILIO, domicilio),
            (self.GRUPO_OFICINA, oficina),
        ]
        ingreso = self.instance.ingreso
        if self.is_bound:
            return
        self.initial['valor_domicilio_cobro'] = ingreso.valor_domicilio
        if self.instance.pk:
            clave = self.instance.estado_domicilio_key
            if clave:
                self.initial['estado_reparacion'] = self._valor_domicilio(clave)
                self.initial['pago_domicilio'] = (
                    'ahora' if (self.instance.valor_final_cobrado or Decimal('0.00')) > 0 else 'despues'
                )
        elif self.initial.get('estado_reparacion') in (None, '', 'pendiente_retiro'):
            # Lo normal a domicilio: se reparó en casa del cliente.
            self.initial['estado_reparacion'] = self._valor_domicilio('reparado')

    def _valor_revision(self, subestado):
        return f'{self.ESTADO_REVISION}:{subestado}'

    def _expandir_revision(self, choices):
        """Cambia la opción Revisión por una opción por cada subcategoría."""
        expandidas = []
        for valor, etiqueta in choices:
            if valor == self.ESTADO_REVISION:
                expandidas.extend(
                    (self._valor_revision(subestado), f'{etiqueta} — {sub_etiqueta}')
                    for subestado, sub_etiqueta in SalidaEquipo.SUBESTADO_REVISION
                )
            else:
                expandidas.append((valor, etiqueta))
        return expandidas

    def clean_estado_reparacion(self):
        """«revision:<subcategoría>» se guarda como estado Revisión más su
        subcategoría (se asigna en _clean_finalizacion)."""
        valor = self.cleaned_data.get('estado_reparacion') or ''
        estado, _separador, subestado = valor.partition(':')
        self._domicilio_elegido = ''
        if estado == self.ESTADO_DOMICILIO and self.es_domicilio:
            # «domicilio:no_reparable» se guarda como «No se pudo reparar»
            # con la marca finalizado_a_domicilio (ver save).
            estados = {clave: est for clave, est, _etiqueta in SalidaEquipo.ESTADOS_DOMICILIO}
            self._domicilio_elegido = subestado if subestado in estados else ''
            self._subestado_revision_elegido = ''
            return estados.get(subestado, '')
        self._subestado_revision_elegido = subestado if estado == self.ESTADO_REVISION else ''
        return estado

    def _limpiar_pago_pendiente(self, cleaned):
        cleaned['metodo_pago_final'] = 'sin_pago'
        cleaned['banco'] = ''
        cleaned['banco_otro'] = ''
        cleaned['tarjeta_app'] = ''
        cleaned['comprobante_url'] = ''
        cleaned['numero_recibo'] = ''
        cleaned['monto_1'] = None
        cleaned['metodo_1'] = ''
        cleaned['banco_1'] = ''
        cleaned['monto_2'] = None
        cleaned['metodo_2'] = ''
        cleaned['banco_2'] = ''

    def _limpiar_cortesia(self, cleaned):
        cleaned['estado_reparacion'] = 'cortesia'
        cleaned['valor_acordado_revision'] = None
        self._limpiar_valor_acordado_adicional(cleaned)
        cleaned['valor_final_cobrado'] = Decimal('0.00')
        self._limpiar_pago_pendiente(cleaned)
        cleaned['metodo_pago_final'] = 'cortesia'
        cleaned['factura_realizada'] = 'no'
        cleaned['factura_nombres'] = ''
        cleaned['factura_cedula'] = ''
        cleaned['factura_correo'] = ''
        cleaned['asesora_notificacion'] = None
        cleaned['mensaje_notificacion'] = ''

    def _limpiar_valor_acordado_adicional(self, cleaned):
        cleaned['aplica_valor_acordado_adicional'] = 'no'
        cleaned['valor_acordado_adicional'] = Decimal('0.00')
        cleaned['motivo_valor_acordado_adicional'] = ''

    def _registrar_notificacion_pendiente(self, tipo, valor, mensaje_default):
        self.notificacion_asesora_tipo = tipo
        self.notificacion_asesora_valor = valor
        self.notificacion_asesora_mensaje_default = mensaje_default

    def _saldo_revision(self, valor_revision_anterior, valor_adicional, sin_valor_acordado=False):
        """Saldo que queda al finalizar en Revisión (no se registra pago ahora)."""
        if sin_valor_acordado:
            # El valor acordado queda en $0: adicional + domicilio − lo pagado.
            return self._saldo_cobro_adicional_despues_de_pago(valor_adicional, Decimal('0.00'))
        if valor_revision_anterior is None:
            return self._saldo_pendiente_despues_de_pago(Decimal('0.00'), valor_adicional)
        if not (self.instance and self.instance.ingreso):
            return Decimal('0.00')
        pendiente = (
            valor_revision_anterior
            + (valor_adicional or Decimal('0.00'))
            + self.instance.ingreso.valor_domicilio_aplicable
            - self._total_abonado_previo()
        )
        return pendiente if pendiente > 0 else Decimal('0.00')

    def _saldo_pendiente_despues_de_pago(
        self,
        valor_pagado_ahora,
        valor_acordado_adicional=Decimal('0.00'),
    ):
        if not (self.instance and self.instance.ingreso):
            return Decimal('0.00')

        ingreso = self.instance.ingreso
        valor_total = (
            (ingreso.valor_acordado or Decimal('0.00'))
            + (valor_acordado_adicional or Decimal('0.00'))
            + ingreso.valor_domicilio_aplicable
        )
        abonado_previo = self._total_abonado_previo()
        pendiente = valor_total - abonado_previo - (valor_pagado_ahora or Decimal('0.00'))
        return pendiente if pendiente > 0 else Decimal('0.00')

    def _total_abonado_previo(self):
        if not (self.instance and self.instance.ingreso):
            return Decimal('0.00')

        ingreso = self.instance.ingreso
        if ingreso.pk:
            # El bodegaje cobrado en abonos no es pago del servicio.
            total = ingreso.total_abonado - ingreso.bodegaje_cobrado_en_abonos
        else:
            total = ingreso.abono_anticipo or Decimal('0.00')
        if self.instance.pk and self.instance.valor_final_cobrado:
            total -= self.instance.valor_final_cobrado
        return total

    def _saldo_cobro_adicional_despues_de_pago(
        self,
        valor_adicional,
        valor_pagado_ahora,
    ):
        if not (self.instance and self.instance.ingreso):
            return Decimal('0.00')

        abonado_previo = self._total_abonado_previo()
        pendiente = (
            (valor_adicional or Decimal('0.00'))
            + self.instance.ingreso.valor_domicilio_aplicable
            - abonado_previo
            - (valor_pagado_ahora or Decimal('0.00'))
        )
        return pendiente if pendiente > 0 else Decimal('0.00')

    def clean(self):
        cleaned = self._clean_finalizacion()
        # Cortesía y demás cierres sin factura llegan con factura "no" y la
        # retención queda limpia; el valor lo calcula la pantalla sobre el saldo.
        self._limpiar_retencion(cleaned)
        self._clean_asesora_factura(cleaned)
        self._clean_repuestos(cleaned)
        return cleaned

    def _preparar_reporte(self, obligatorio):
        campo = self.fields['reporte_tecnico']
        campo.required = obligatorio
        if obligatorio:
            campo.error_messages['required'] = self.MENSAJE_REPORTE
            campo.widget.attrs['placeholder'] = 'Escribe qué se le realizó al equipo (obligatorio)'

    def clean_reporte_tecnico(self):
        reporte = self.cleaned_data.get('reporte_tecnico') or ''
        # Texto libre, pero texto: «.», «-» o «123» no cuentan como reporte.
        if self.fields['reporte_tecnico'].required and not any(c.isalpha() for c in reporte):
            raise forms.ValidationError(self.MENSAJE_REPORTE)
        return reporte

    def _preparar_repuestos(self):
        self.repuestos_caja = []
        self.total_repuestos_caja = Decimal('0.00')
        if not self.pedir_repuestos:
            # Sin la pregunta, la finalización no toca lo ya declarado.
            del self.fields['uso_repuestos']
            del self.fields['detalle_repuestos']
            del self.fields['costo_repuestos']
            del self.fields['forma_pago_repuestos']
            del self.fields['banco_repuestos']
            del self.fields['banco_otro_repuestos']
            return
        # Repuestos que caja (la asesora) ya registró para este equipo: el técnico
        # los ve con su valor y no los vuelve a escribir. Lo suyo es solo lo que
        # no está en esa lista.
        from .repuestos_equipo import repuestos_caja, total
        ingreso = self.instance.ingreso if self.instance.ingreso_id else None
        self.repuestos_caja = repuestos_caja(ingreso)
        self.total_repuestos_caja = total(self.repuestos_caja)
        campo = self.fields['uso_repuestos']
        campo.required = True
        campo.choices = [('si', 'Sí'), ('no', 'No')]
        campo.widget = forms.RadioSelect(choices=campo.choices)
        campo.label = '¿Has usado repuestos para reparar este equipo?'
        campo.error_messages['required'] = 'Indica si usaste repuestos para este equipo (Sí o No).'
        self.fields['detalle_repuestos'].required = False
        self.fields['detalle_repuestos'].label = (
            'Otro repuesto que no está en la lista de caja' if self.repuestos_caja
            else 'Nombre del repuesto o repuestos usados'
        )
        costo = self.fields['costo_repuestos']
        costo.required = False
        costo.label = 'Valor de este repuesto (USD)'
        if self.instance.uso_repuestos != 'si' or not self.instance.costo_repuestos:
            self.initial['costo_repuestos'] = None
        # Cómo pagó el técnico ese repuesto: la asesora de caja lo ve en Seguimiento de pago.
        forma = self.fields['forma_pago_repuestos']
        forma.required = False
        forma.choices = SalidaEquipo.FORMAS_PAGO_REPUESTOS
        forma.widget = forms.RadioSelect(choices=forma.choices)
        forma.label = '¿Cómo se pagó el repuesto?'
        # Con transferencia, de qué banco (como en los pagos).
        banco = self.fields['banco_repuestos']
        banco.required = False
        banco.choices = [('', 'Elige el banco')] + list(IngresoEquipo.BANCOS)
        banco.label = '¿De qué banco fue la transferencia?'
        self.fields['banco_otro_repuestos'].required = False
        self.fields['banco_otro_repuestos'].label = 'Nombre del banco'
        self._agregar_repuestos_adicionales()

    SUFIJOS_REPUESTOS = [''] + [f'_{n}' for n in range(2, RepuestoTecnicoAdicional.MAXIMO + 1)]

    def _agregar_repuestos_adicionales(self):
        """Campos de los repuestos 2 a 5 («+ Agregar otro repuesto»), con lo ya guardado.

        Cada uno pide lo mismo que el primero: nombre, valor y forma de pago."""
        guardados = {}
        if self.instance.pk and self.instance.uso_repuestos == 'si':
            guardados = {r.orden: r for r in self.instance.repuestos_adicionales.all()}
        for sufijo in self.SUFIJOS_REPUESTOS[1:]:
            orden = int(sufijo[1:])
            self.fields[f'detalle_repuestos{sufijo}'] = forms.CharField(
                required=False, max_length=200, label='Nombre del repuesto',
                widget=forms.TextInput(attrs={
                    'class': 'form-input', 'maxlength': '200', 'placeholder': 'Ej.: Rodillo de arrastre',
                }),
            )
            self.fields[f'costo_repuestos{sufijo}'] = forms.DecimalField(
                required=False, max_digits=10, decimal_places=2, label='Valor de este repuesto (USD)',
                widget=forms.NumberInput(attrs={
                    'class': 'form-input', 'step': '0.01', 'min': '0.01',
                    'inputmode': 'decimal', 'placeholder': 'Ej.: 12.00',
                }),
            )
            self.fields[f'forma_pago_repuestos{sufijo}'] = forms.ChoiceField(
                required=False, label='¿Cómo se pagó el repuesto?',
                choices=SalidaEquipo.FORMAS_PAGO_REPUESTOS, widget=forms.RadioSelect,
            )
            self.fields[f'banco_repuestos{sufijo}'] = forms.ChoiceField(
                required=False, label='¿De qué banco fue la transferencia?',
                choices=[('', 'Elige el banco')] + list(IngresoEquipo.BANCOS),
                widget=forms.Select(attrs={'class': 'form-input'}),
            )
            self.fields[f'banco_otro_repuestos{sufijo}'] = forms.CharField(
                required=False, max_length=100, label='Nombre del banco',
                widget=forms.TextInput(attrs={
                    'class': 'form-input', 'maxlength': '100', 'placeholder': 'Nombre del banco',
                }),
            )
            guardado = guardados.get(orden)
            if guardado is not None:
                self.initial.update({
                    f'detalle_repuestos{sufijo}': guardado.detalle,
                    f'costo_repuestos{sufijo}': guardado.costo,
                    f'forma_pago_repuestos{sufijo}': guardado.forma_pago,
                    f'banco_repuestos{sufijo}': guardado.banco,
                    f'banco_otro_repuestos{sufijo}': guardado.banco_otro,
                })

    @property
    def bloques_repuestos_adicionales(self):
        """Repuestos 2 a 5 para la plantilla; `visible` si ya tiene datos o errores."""
        bloques = []
        for sufijo in self.SUFIJOS_REPUESTOS[1:]:
            campos = {
                'detalle': self[f'detalle_repuestos{sufijo}'],
                'costo': self[f'costo_repuestos{sufijo}'],
                'forma_pago': self[f'forma_pago_repuestos{sufijo}'],
                'banco': self[f'banco_repuestos{sufijo}'],
                'banco_otro': self[f'banco_otro_repuestos{sufijo}'],
            }
            con_datos = any(
                str(campos[c].value() or '').strip() for c in ('detalle', 'costo')
            ) or any(campo.errors for campo in campos.values())
            bloques.append({'orden': int(sufijo[1:]), 'visible': con_datos, **campos})
        return bloques

    def _vaciar_repuesto(self, cleaned, sufijo):
        cleaned[f'costo_repuestos{sufijo}'] = Decimal('0.00') if not sufijo else None
        cleaned[f'detalle_repuestos{sufijo}'] = ''
        cleaned[f'forma_pago_repuestos{sufijo}'] = ''
        cleaned[f'banco_repuestos{sufijo}'] = ''
        cleaned[f'banco_otro_repuestos{sufijo}'] = ''

    def _validar_repuesto(self, cleaned, sufijo):
        """Un repuesto con datos: nombre, valor mayor a $0 y forma de pago (con su banco)."""
        primero = not sufijo
        campo_detalle, campo_costo = f'detalle_repuestos{sufijo}', f'costo_repuestos{sufijo}'
        campo_forma = f'forma_pago_repuestos{sufijo}'
        costo = cleaned.get(campo_costo)
        if not cleaned.get(campo_detalle) and campo_detalle not in self.errors:
            self.add_error(campo_detalle, (
                'Escribe el nombre del otro repuesto que usaste (o deja los dos campos vacíos).'
                if primero and self.repuestos_caja
                else 'Escribe el nombre del repuesto que usaste.' if primero
                else 'Escribe el nombre de este repuesto (o quítalo).'
            ))
        if (costo is None or costo <= 0) and campo_costo not in self.errors:
            self.add_error(campo_costo, (
                'Indica cuánto gastaste en ese otro repuesto (mayor a $0).'
                if primero and self.repuestos_caja
                else 'Indica cuánto costó el repuesto (mayor a $0).'
            ))
        if not cleaned.get(campo_forma) and campo_forma not in self.errors:
            self.add_error(campo_forma, 'Indica si el repuesto se pagó en efectivo, por transferencia o con Payphone.')
        self._clean_banco_repuestos(cleaned, sufijo)

    def _clean_repuestos(self, cleaned):
        # Repuestos 2 a 5 ya limpios, para guardarlos con la finalización (ver save).
        self.repuestos_adicionales = []
        if 'uso_repuestos' not in self.fields:
            return
        if cleaned.get('uso_repuestos') != 'si':
            for sufijo in self.SUFIJOS_REPUESTOS:
                self._vaciar_repuesto(cleaned, sufijo)
            return
        llenos = []
        for sufijo in self.SUFIJOS_REPUESTOS:
            detalle = (cleaned.get(f'detalle_repuestos{sufijo}') or '').strip()
            cleaned[f'detalle_repuestos{sufijo}'] = detalle
            costo = cleaned.get(f'costo_repuestos{sufijo}')
            sin_costo = costo is None or costo <= 0
            if detalle or not sin_costo or f'costo_repuestos{sufijo}' in self.errors:
                llenos.append(sufijo)
            else:
                # Bloque vacío: no se usó (o se quitó).
                self._vaciar_repuesto(cleaned, sufijo)
        if not llenos and not self.repuestos_caja:
            # Sin lista de caja, con «Sí» hay que declarar al menos un repuesto.
            llenos = ['']
        for sufijo in llenos:
            self._validar_repuesto(cleaned, sufijo)
        # Se guardan en orden, sin huecos: el primero con datos va en la finalización.
        repuestos = [
            {
                'detalle': cleaned.get(f'detalle_repuestos{sufijo}'),
                'costo': cleaned.get(f'costo_repuestos{sufijo}'),
                'forma_pago': cleaned.get(f'forma_pago_repuestos{sufijo}'),
                'banco': cleaned.get(f'banco_repuestos{sufijo}'),
                'banco_otro': cleaned.get(f'banco_otro_repuestos{sufijo}'),
            }
            for sufijo in llenos
        ]
        if repuestos:
            primero = repuestos[0]
            cleaned['detalle_repuestos'] = primero['detalle']
            cleaned['costo_repuestos'] = primero['costo']
            cleaned['forma_pago_repuestos'] = primero['forma_pago']
            cleaned['banco_repuestos'] = primero['banco']
            cleaned['banco_otro_repuestos'] = primero['banco_otro']
        else:
            self._vaciar_repuesto(cleaned, '')
        self.repuestos_adicionales = repuestos[1:]

    def _clean_asesora_factura(self, cleaned):
        if 'asesora_factura' not in self.fields:
            return
        if cleaned.get('factura_realizada') != 'si':
            cleaned['asesora_factura'] = None
            return
        if not cleaned.get('asesora_factura') and 'asesora_factura' not in self.errors:
            self.add_error('asesora_factura', 'Elige la asesora que realizará la factura.')

    def _clean_adicional_tras_salida(self, cleaned):
        """
        Equipo reparado que ya salió: el adicional solo puede cubrir lo que el
        cliente ya pagó de más, para no crear una deuda después de la salida.
        Los pagos registrados en la salida no cambian.
        """
        for campo in (
            'valor_final_cobrado', 'valor_acordado_revision', 'metodo_pago_final',
            'banco', 'banco_otro', 'tarjeta_app', 'comprobante_url', 'numero_recibo',
            'monto_1', 'metodo_1', 'banco_1', 'monto_2', 'metodo_2', 'banco_2',
        ):
            cleaned[campo] = getattr(self.instance, campo)

        if cleaned.get('aplica_valor_acordado_adicional') != 'si':
            self._limpiar_valor_acordado_adicional(cleaned)
            return

        valor = cleaned.get('valor_acordado_adicional') or Decimal('0.00')
        motivo = (cleaned.get('motivo_valor_acordado_adicional') or '').strip()
        actual = (
            self.instance.valor_acordado_adicional
            if self.instance.tiene_valor_acordado_adicional
            else Decimal('0.00')
        )
        maximo = actual + self.instance.ingreso.saldo_a_favor
        if valor < Decimal('0.01'):
            self.add_error(
                'valor_acordado_adicional',
                'Ingresa un valor adicional de al menos $0.01.',
            )
        elif valor > maximo:
            self.add_error(
                'valor_acordado_adicional',
                f'El equipo ya salió: el adicional no puede pasar de ${maximo:.2f}, '
                'lo que el cliente ya pagó de más.',
            )
        if not motivo:
            self.add_error(
                'motivo_valor_acordado_adicional',
                'Explica por qué se aplica el valor acordado adicional.',
            )
        cleaned['motivo_valor_acordado_adicional'] = motivo

    def _clean_finalizacion(self):
        cleaned = super().clean()
        estado_reparacion = cleaned.get('estado_reparacion')
        self.notificacion_asesora_tipo = None
        self.notificacion_asesora_valor = Decimal('0.00')
        self.notificacion_asesora_mensaje_default = ''

        if self.instance and self.instance.ingreso and self.instance.ingreso.estado == 'cortesia':
            self._limpiar_cortesia(cleaned)
            return cleaned

        if self._domicilio_elegido:
            return self._clean_domicilio(cleaned)

        pago_domicilio = (
            self.instance.valor_final_cobrado or Decimal('0.00')
            if self._era_domicilio and self.es_domicilio
            else Decimal('0.00')
        )
        if pago_domicilio > 0:
            # Pasarlo a la oficina borraría o cambiaría el pago cobrado en casa
            # del cliente (Revisión lo deja en $0). Primero se pasa a Pagos.
            self.add_error(
                'estado_reparacion',
                f'Este equipo tiene un pago de ${pago_domicilio:.2f} cobrado a domicilio. '
                'Para llevarlo a la oficina, primero guárdalo con «Pago después» y '
                'registra ese pago en Pagos; así no se pierde.',
            )
            return cleaned

        # Validar que no se pueda marcar como retirado si hay saldo pendiente
        if estado_reparacion == 'retirado':
            if self.instance and self.instance.ingreso and self.instance.ingreso.diferencia > 0:
                self.add_error('estado_reparacion', f'No se puede marcar como retirado porque hay un saldo pendiente de ${self.instance.ingreso.diferencia}. El cliente debe pagar todo primero.')
            if self.instance and self.instance.pk and self.instance.fecha_retiro_real:
                self._clean_adicional_tras_salida(cleaned)
                return cleaned
            # El cargo adicional forma parte del valor histórico del trabajo y
            # debe conservarse cuando el equipo pasa de pendiente a retirado.
            if self.instance and self.instance.pk:
                cleaned['aplica_valor_acordado_adicional'] = (
                    self.instance.aplica_valor_acordado_adicional
                )
                cleaned['valor_acordado_adicional'] = self.instance.valor_acordado_adicional
                cleaned['motivo_valor_acordado_adicional'] = (
                    self.instance.motivo_valor_acordado_adicional
                )
            cleaned['valor_final_cobrado'] = Decimal('0.00')
            cleaned['valor_acordado_revision'] = None
            self._limpiar_pago_pendiente(cleaned)
            return cleaned

        valor_adicional = Decimal('0.00')
        if (
            estado_reparacion == self.ESTADO_REVISION
            and self.fields['estado_reparacion'].disabled
            and self.instance.pk
        ):
            # Revisión con la salida ya confirmada: el valor adicional no cambia.
            cleaned['aplica_valor_acordado_adicional'] = self.instance.aplica_valor_acordado_adicional
            cleaned['valor_acordado_adicional'] = self.instance.valor_acordado_adicional
            cleaned['motivo_valor_acordado_adicional'] = self.instance.motivo_valor_acordado_adicional
            if self.instance.tiene_valor_acordado_adicional:
                valor_adicional = self.instance.valor_acordado_adicional
        elif estado_reparacion in self.ESTADOS_COBRO_ADICIONAL:
            es_no_quiso = self.ESTADO_NO_QUISO in (estado_reparacion, self._subestado_revision_elegido)
            aplica_adicional = cleaned.get('aplica_valor_acordado_adicional') or ''
            if es_no_quiso and aplica_adicional not in ('si', 'no'):
                self.add_error(
                    'aplica_valor_acordado_adicional',
                    'Cliente no quiso reparar: elige Sí o No en el valor adicional.',
                )
            if aplica_adicional == 'si':
                valor_adicional = cleaned.get('valor_acordado_adicional') or Decimal('0.00')
                motivo_adicional = (
                    cleaned.get('motivo_valor_acordado_adicional') or ''
                ).strip()
                if es_no_quiso and not motivo_adicional:
                    motivo_adicional = self.MOTIVO_ADICIONAL_NO_QUISO
                if valor_adicional < Decimal('0.01'):
                    self.add_error(
                        'valor_acordado_adicional',
                        'Ingresa un valor adicional de al menos $0.01.',
                    )
                if not motivo_adicional:
                    self.add_error(
                        'motivo_valor_acordado_adicional',
                        'Explica por qué se aplica el valor acordado adicional.',
                    )
                cleaned['motivo_valor_acordado_adicional'] = motivo_adicional
            else:
                self._limpiar_valor_acordado_adicional(cleaned)
        else:
            self._limpiar_valor_acordado_adicional(cleaned)
                
        metodo = cleaned.get('metodo_pago_final')
        valor = cleaned.get('valor_final_cobrado') or Decimal('0.00')
        banco = cleaned.get('banco')
        banco_otro = cleaned.get('banco_otro')
        tarjeta_app = cleaned.get('tarjeta_app')

        if estado_reparacion == self.ESTADO_REVISION:
            # Con la salida ya confirmada el resultado y su subcategoría no
            # cambian (el campo está bloqueado y conserva lo guardado).
            if not self.fields['estado_reparacion'].disabled:
                if self._subestado_revision_elegido:
                    self.instance.subestado_revision = self._subestado_revision_elegido
                else:
                    self.add_error(
                        'estado_reparacion',
                        'Elige la Revisión con su subcategoría: Equipo en prueba (test), '
                        'No se pudo reparar, No se pudo reparar por falta de repuesto '
                        'o Cliente no quiso reparar.',
                    )
            # Se cobra el valor acordado del equipo + el valor adicional
            # opcional. Una revisión anterior con «valor acordado por
            # revisión» lo conserva (ese valor reemplaza al valor acordado).
            valor_revision_anterior = (
                self.instance.valor_acordado_revision
                if self.instance
                and self.instance.pk
                and self.instance.estado_reparacion == self.ESTADO_REVISION
                else None
            )
            cleaned['valor_acordado_revision'] = valor_revision_anterior
            # No se pudo reparar / Cliente no quiso reparar: el valor acordado
            # (también un valor de revisión anterior) queda en $0; se cobra el
            # adicional + domicilio − lo pagado. El valor anterior se guarda
            # por si vuelve a Equipo en prueba.
            sin_valor_acordado = (
                self.instance.subestado_revision in SalidaEquipo.SUBESTADOS_REVISION_SIN_VALOR_ACORDADO
            )
            saldo_pendiente = self._saldo_revision(
                valor_revision_anterior,
                valor_adicional,
                sin_valor_acordado=sin_valor_acordado,
            )
            if saldo_pendiente > 0:
                if not cleaned.get('asesora_notificacion'):
                    self.add_error(
                        'asesora_notificacion',
                        'Selecciona la asesora que recibirá esta notificación.'
                    )
                self._registrar_notificacion_pendiente(
                    NotificacionAsesora.TIPO_REVISION_PENDIENTE,
                    saldo_pendiente,
                    (
                        'El equipo {codigo} salió en estado Revisión. '
                        'Saldo pendiente: ${valor:.2f}. No entregar hasta registrar el pago.'
                    ),
                )
            else:
                cleaned['asesora_notificacion'] = None
                cleaned['mensaje_notificacion'] = ''
            cleaned['valor_final_cobrado'] = Decimal('0.00')
            self._limpiar_pago_pendiente(cleaned)
            return cleaned

        cleaned['valor_acordado_revision'] = None
        self.instance.subestado_revision = ''

        if estado_reparacion == 'garantia_fallos_adicionales':
            if valor <= 0:
                self.add_error(
                    'valor_final_cobrado',
                    'Ingresa el valor acordado por los fallos adicionales.'
                )
            if not cleaned.get('asesora_notificacion'):
                self.add_error(
                    'asesora_notificacion',
                    'Selecciona la asesora que recibirá esta notificación.'
                )
            self._registrar_notificacion_pendiente(
                NotificacionAsesora.TIPO_FALLOS_ADICIONALES,
                valor,
                (
                    'El equipo {codigo} salió por garantía con fallos adicionales. '
                    'Valor acordado pendiente: ${valor:.2f}.'
                ),
            )
            self._limpiar_pago_pendiente(cleaned)
            return cleaned

        if estado_reparacion in self.ESTADOS_REVISION_PENDIENTE:
            aplica_adicional = cleaned.get('aplica_valor_acordado_adicional') == 'si'
            if not aplica_adicional:
                cleaned['valor_final_cobrado'] = Decimal('0.00')
                self._limpiar_pago_pendiente(cleaned)
                cleaned['asesora_notificacion'] = None
                cleaned['mensaje_notificacion'] = ''
                return cleaned

            saldo_antes_de_pago = self._saldo_cobro_adicional_despues_de_pago(
                valor_adicional,
                Decimal('0.00'),
            )
            if valor < 0:
                self.add_error(
                    'valor_final_cobrado',
                    'El valor pagado ahora no puede ser negativo.',
                )
            if valor > saldo_antes_de_pago:
                self.add_error(
                    'valor_final_cobrado',
                    (
                        'El pago recibido no puede superar el saldo del cobro '
                        f'adicional (${saldo_antes_de_pago:.2f}).'
                    ),
                )

            if valor <= 0:
                cleaned['valor_final_cobrado'] = Decimal('0.00')
                self._limpiar_pago_pendiente(cleaned)
                metodo = 'sin_pago'
                banco = ''
                banco_otro = ''
                tarjeta_app = ''
            elif metodo in ('', 'sin_pago', 'cortesia', None):
                self.add_error(
                    'metodo_pago_final',
                    'Selecciona cómo se recibió el pago: efectivo, transferencia, tarjeta o mixto.',
                )

            saldo_pendiente = self._saldo_cobro_adicional_despues_de_pago(
                valor_adicional,
                valor,
            )
            if saldo_pendiente > 0:
                if not cleaned.get('asesora_notificacion'):
                    self.add_error(
                        'asesora_notificacion',
                        'Selecciona la asesora que recibirá esta notificación.'
                    )
                self._registrar_notificacion_pendiente(
                    NotificacionAsesora.TIPO_COBRO_ADICIONAL,
                    saldo_pendiente,
                    (
                        'El equipo {codigo} tiene un cobro adicional con saldo '
                        'pendiente de ${valor:.2f}. No entregar hasta registrar el pago.'
                    ),
                )

        if estado_reparacion == 'pendiente_retiro':
            if not (self.instance and self.instance.pk):
                valor = Decimal('0.00')
                cleaned['valor_final_cobrado'] = valor
                self._limpiar_pago_pendiente(cleaned)
                metodo = 'sin_pago'
                banco = ''
                banco_otro = ''
                tarjeta_app = ''
            saldo_pendiente = self._saldo_pendiente_despues_de_pago(
                valor,
                valor_adicional,
            )
            if saldo_pendiente > 0:
                if not cleaned.get('asesora_notificacion'):
                    self.add_error(
                        'asesora_notificacion',
                        'Selecciona la asesora que recibirá esta notificación.'
                    )
                self._registrar_notificacion_pendiente(
                    NotificacionAsesora.TIPO_SALDO_RETIRO,
                    saldo_pendiente,
                    (
                        'El equipo {codigo} ya está listo para retiro, pero mantiene '
                        'saldo pendiente de ${valor:.2f}. No entregar hasta registrar el pago.'
                    ),
                )

        self._validar_metodo_pago(cleaned, metodo, valor, banco, banco_otro, tarjeta_app)
        return cleaned

    def total_domicilio_a_cobrar(self, valor_domicilio=None):
        """Total del cierre a domicilio, antes de restar lo ya pagado.

        Reparado: valor acordado + valor a domicilio. No se pudo / No quiso
        reparar: solo el valor a domicilio (el valor acordado no aplica).
        """
        ingreso = self.instance.ingreso
        if self._domicilio_elegido in SalidaEquipo.ESTADOS_DOMICILIO_SIN_REPARAR:
            return valor_domicilio if valor_domicilio is not None else ingreso.valor_domicilio
        return (ingreso.valor_acordado or Decimal('0.00')) + ingreso.valor_domicilio_aplicable

    def _clean_domicilio(self, cleaned):
        """Cierre a domicilio: el equipo se queda con el cliente, sin retiro ni
        bodegaje. Se elige Pago ahora (con su método) o Pago después."""
        self.instance.subestado_revision = ''
        cleaned['valor_acordado_revision'] = None
        self._limpiar_valor_acordado_adicional(cleaned)
        cleaned['asesora_notificacion'] = None
        cleaned['mensaje_notificacion'] = ''

        valor_domicilio = None
        if self._domicilio_elegido in SalidaEquipo.ESTADOS_DOMICILIO_SIN_REPARAR:
            valor_domicilio = cleaned.get('valor_domicilio_cobro')
            if valor_domicilio is None:
                self.add_error(
                    'valor_domicilio_cobro',
                    'Ingresa el valor a domicilio que paga el cliente (puede ser $0.00).',
                )
                valor_domicilio = Decimal('0.00')
        cleaned['valor_domicilio_cobro'] = valor_domicilio

        saldo_antes_de_pago = max(
            self.total_domicilio_a_cobrar(valor_domicilio) - self._total_abonado_previo(),
            Decimal('0.00'),
        )
        pago = cleaned.get('pago_domicilio') or ''
        valor = cleaned.get('valor_final_cobrado') or Decimal('0.00')
        metodo = cleaned.get('metodo_pago_final')

        if pago not in ('ahora', 'despues'):
            self.add_error('pago_domicilio', 'Elige Pago ahora o Pago después.')
        if pago != 'ahora' or (saldo_antes_de_pago <= 0 and valor <= 0):
            # Pago después (o nada que cobrar): el saldo queda pendiente en Pagos.
            cleaned['valor_final_cobrado'] = Decimal('0.00')
            self._limpiar_pago_pendiente(cleaned)
            return cleaned

        if valor <= 0:
            self.add_error(
                'valor_final_cobrado',
                'Ingresa el valor que paga el cliente ahora.',
            )
        elif valor > saldo_antes_de_pago:
            self.add_error(
                'valor_final_cobrado',
                f'El pago no puede superar el saldo pendiente (${saldo_antes_de_pago:.2f}).',
            )
        if metodo in ('', 'sin_pago', 'cortesia', None):
            self.add_error(
                'metodo_pago_final',
                'Selecciona cómo pagó el cliente: efectivo, transferencia, tarjeta o mixto.',
            )
        self._validar_metodo_pago(
            cleaned,
            metodo,
            valor,
            cleaned.get('banco'),
            cleaned.get('banco_otro'),
            cleaned.get('tarjeta_app'),
        )
        return cleaned

    def _validar_metodo_pago(self, cleaned, metodo, valor, banco, banco_otro, tarjeta_app):
        if metodo == 'mixto':
            monto1 = cleaned.get('monto_1') or Decimal('0.00')
            metodo1 = cleaned.get('metodo_1')
            banco1 = cleaned.get('banco_1')
            monto2 = cleaned.get('monto_2') or Decimal('0.00')
            metodo2 = cleaned.get('metodo_2')
            banco2 = cleaned.get('banco_2')

            if not monto1 or monto1 <= 0:
                self.add_error('monto_1', 'Debe ingresar el primer monto.')
            if not metodo1:
                self.add_error('metodo_1', 'Debe seleccionar el primer método.')
            elif metodo1 == 'transferencia' and not banco1:
                self.add_error('banco_1', 'Debe seleccionar un banco para la transferencia.')

            if not monto2 or monto2 <= 0:
                self.add_error('monto_2', 'Debe ingresar el segundo monto.')
            if not metodo2:
                self.add_error('metodo_2', 'Debe seleccionar el segundo método.')
            elif metodo2 == 'transferencia' and not banco2:
                self.add_error('banco_2', 'Debe seleccionar un banco para la transferencia.')

            if (monto1 + monto2) != valor:
                self.add_error('metodo_pago_final', 'La suma de los montos mixtos debe ser igual al valor cobrado.')
        elif metodo == 'transferencia':
            if not banco:
                self.add_error('banco', 'Indica el banco usado para la transferencia.')
            if banco == 'otro' and not banco_otro:
                self.add_error('banco_otro', 'Escribe el nombre del banco.')
        elif metodo == 'tarjeta':
            if not tarjeta_app:
                self.add_error('tarjeta_app', 'Selecciona la aplicación o tarjeta usada para el pago.')

    def save(self, commit=True):
        salida = super().save(commit=False)
        pendientes = getattr(self, 'repuestos_adicionales', None)
        if 'uso_repuestos' in self.fields and pendientes is not None:
            # Repuestos 2 a 5: los guarda la señal post_save de la finalización (con
            # sus egresos), también cuando la vista guarda con commit=False y luego
            # llama a salida.save().
            salida._repuestos_adicionales = list(pendientes)
        valor_fallos_adicionales = None
        if salida.estado_reparacion == 'garantia_fallos_adicionales':
            valor_fallos_adicionales = self.cleaned_data.get('valor_final_cobrado') or Decimal('0.00')
            salida.valor_final_cobrado = Decimal('0.00')
            salida.metodo_pago_final = 'sin_pago'
            salida.numero_recibo = ''
            salida.banco = ''
            salida.banco_otro = ''
            salida.tarjeta_app = ''
            salida.comprobante_url = ''
            salida.monto_1 = None
            salida.metodo_1 = ''
            salida.banco_1 = ''
            salida.monto_2 = None
            salida.metodo_2 = ''
            salida.banco_2 = ''
        elif salida.estado_reparacion == self.ESTADO_REVISION:
            # None en las revisiones nuevas: cobran valor acordado + adicional.
            salida.valor_acordado_revision = self.cleaned_data.get('valor_acordado_revision')
            salida.valor_final_cobrado = Decimal('0.00')
            salida.metodo_pago_final = 'sin_pago'
            salida.numero_recibo = ''
            salida.banco = ''
            salida.banco_otro = ''
            salida.tarjeta_app = ''
            salida.comprobante_url = ''
            salida.monto_1 = None
            salida.metodo_1 = ''
            salida.banco_1 = ''
            salida.monto_2 = None
            salida.metodo_2 = ''
            salida.banco_2 = ''
        else:
            salida.valor_acordado_revision = None

        valor_domicilio_nuevo = self._aplicar_domicilio(salida) if self.es_domicilio else None

        salida.cliente_recibe_conforme = 'si' if salida.es_positivo else 'no'
        reporte = self.cleaned_data.get('reporte_tecnico')

        if hasattr(salida, 'ingreso') and salida.ingreso:
            salida.ingreso.reporte_tecnico = reporte
            if valor_fallos_adicionales is not None:
                salida.ingreso.valor_acordado = valor_fallos_adicionales
            if valor_domicilio_nuevo is not None:
                salida.ingreso.valor_domicilio = valor_domicilio_nuevo
            if commit:
                update_fields = ['reporte_tecnico']
                if valor_fallos_adicionales is not None:
                    update_fields.append('valor_acordado')
                if valor_domicilio_nuevo is not None:
                    update_fields.append('valor_domicilio')
                salida.ingreso.save(update_fields=update_fields)
                
        if commit:
            salida.save()
            self.save_m2m()
        return salida

    def _aplicar_domicilio(self, salida):
        """Marca el cierre a domicilio o lo deshace si se lleva a la oficina.

        Devuelve el nuevo valor a domicilio del ingreso (solo en No se pudo /
        No quiso reparar a domicilio, donde es editable) o None.
        """
        if self._domicilio_elegido:
            # El equipo se queda con el cliente: salió el mismo día del
            # servicio, sin pendiente de retiro ni bodegaje.
            salida.finalizado_a_domicilio = True
            salida.subestado_revision = ''
            salida.valor_acordado_revision = None
            salida.fecha_retiro_real = salida.fecha_salida
            salida.bodegaje_dias_congelado = 0
            salida.bodegaje_monto_congelado = Decimal('0.00')
            salida.bodegaje_aplicado_al_pago = False
            if self._domicilio_elegido in SalidaEquipo.ESTADOS_DOMICILIO_SIN_REPARAR:
                return self.cleaned_data.get('valor_domicilio_cobro')
            return None
        if self._era_domicilio:
            # Antes se cerró a domicilio y ahora se lleva a la oficina: vuelve
            # al flujo de siempre (pendiente de retiro, bodegaje, asesora).
            salida.finalizado_a_domicilio = False
            salida.fecha_retiro_real = None
            salida.retiro_confirmado_por = None
            salida.bodegaje_dias_congelado = None
            salida.bodegaje_monto_congelado = None
            salida.bodegaje_aplicado_al_pago = False
        return None


# ─────────────────────────────────────────────────────────
# Egresos / Categorías de egreso
# ─────────────────────────────────────────────────────────

class CategoriaEgresoForm(forms.ModelForm):
    class Meta:
        model = CategoriaEgreso
        fields = ['nombre', 'descripcion', 'color', 'icono', 'orden', 'activo']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-input'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-input', 'rows': 2}),
            'color': forms.Select(attrs={'class': 'form-input'}),
            'icono': forms.TextInput(attrs={'class': 'form-input', 'placeholder': '🔧'}),
            'orden': forms.NumberInput(attrs={'class': 'form-input'}),
        }


class EgresoForm(forms.ModelForm):
    class Meta:
        model = Egreso
        fields = [
            'fecha', 'sede', 'categoria', 'concepto', 'asesora', 'monto', 'notas',
            'metodo', 'banco', 'banco_otro', 'tarjeta_app', 'comprobante_url', 'numero_recibo',
            'monto_1', 'metodo_1', 'banco_1', 'banco_otro_1', 'tarjeta_app_1',
            'monto_2', 'metodo_2', 'banco_2', 'banco_otro_2', 'tarjeta_app_2',
            'factura_realizada', 'factura_nombres', 'factura_cedula', 'factura_correo'
        ]
        widgets = {
            'fecha': forms.DateInput(attrs={'class': 'form-input', 'type': 'date'}),
            'sede': forms.Select(attrs={'class': 'form-input'}),
            'categoria': forms.Select(attrs={'class': 'form-input'}),
            'concepto': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Ej.: Compra de repuestos PS3',
            }),
            'asesora': forms.Select(attrs={'class': 'form-input'}),
            'monto': forms.NumberInput(attrs={
                'class': 'form-input', 'step': '0.01', 'min': '0.01',
            }),
            'notas': forms.Textarea(attrs={'class': 'form-input', 'rows': 3}),
            'metodo': forms.Select(attrs={'class': 'form-input'}),
            'banco': forms.Select(attrs={'class': 'form-input'}),
            'banco_otro': forms.TextInput(attrs={'class': 'form-input'}),
            'tarjeta_app': forms.Select(attrs={'class': 'form-input'}),
            'comprobante_url': forms.URLInput(attrs={'class': 'form-input'}),
            'numero_recibo': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Se genera automáticamente si lo dejas vacío',
            }),
            'monto_1': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0'}),
            'metodo_1': forms.Select(attrs={'class': 'form-input'}),
            'banco_1': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Banco si aplica'}),
            'banco_otro_1': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Otro banco si aplica'}),
            'tarjeta_app_1': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Tarjeta / App si aplica'}),
            'monto_2': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0'}),
            'metodo_2': forms.Select(attrs={'class': 'form-input'}),
            'banco_2': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Banco si aplica'}),
            'banco_otro_2': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Otro banco si aplica'}),
            'tarjeta_app_2': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Tarjeta / App si aplica'}),
            'factura_realizada': forms.Select(attrs={'class': 'form-input'}),
            'factura_nombres': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Nombres del titular de factura'}),
            'factura_cedula': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Cédula / RUC',
                'pattern': '[0-9]+',
                'title': 'Por favor ingrese solo números.',
                'oninvalid': 'this.setCustomValidity("Por favor ingrese solo valores numéricos para Cédula o RUC.")',
                'oninput': 'this.setCustomValidity("")',
            }),
            'factura_correo': forms.EmailInput(attrs={
                'class': 'form-input', 'placeholder': 'Correo electrónico',
                'title': 'Por favor ingrese un correo válido.',
                'oninvalid': 'this.setCustomValidity("Por favor incluya un signo @ y el dominio en la dirección de correo.")',
                'oninput': 'this.setCustomValidity("")',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['categoria'].queryset = CategoriaEgreso.objects.filter(activo=True)
        self.fields['categoria'].empty_label = '— Selecciona categoría —'
        _campo_asesora(self.fields['asesora'], self.instance.asesora_id)
        self.fields['asesora'].empty_label = '— Ninguna —'
        _campo_oficina(self.fields['sede'])

    def clean(self):
        cleaned = super().clean()
        monto = cleaned.get('monto') or Decimal('0.00')
        if monto <= 0:
            self.add_error('monto', 'El monto debe ser mayor que cero.')
        _validar_pago_egreso(self, cleaned, monto)
        return cleaned


def _validar_pago_egreso(form, cleaned, monto, app_en_mixto=False):
    """Método de pago de un egreso: banco, tarjeta/app o las dos partes del mixto.

    `app_en_mixto` pide además la tarjeta/app de cada parte del mixto pagada con tarjeta.
    """
    metodo = cleaned.get('metodo')
    if metodo == 'transferencia':
        banco = cleaned.get('banco') or ''
        if not banco:
            form.add_error('banco', 'Indica el banco usado para el egreso.')
        if banco == 'otro' and not (cleaned.get('banco_otro') or '').strip():
            form.add_error('banco_otro', 'Especifica el nombre del banco.')
    elif metodo == 'tarjeta' and not cleaned.get('tarjeta_app'):
        form.add_error('tarjeta_app', 'Selecciona la tarjeta o aplicación usada.')
    elif metodo == 'mixto':
        monto_1 = cleaned.get('monto_1') or Decimal('0.00')
        monto_2 = cleaned.get('monto_2') or Decimal('0.00')
        if monto_1 <= 0:
            form.add_error('monto_1', 'Ingresa el primer monto.')
        if monto_2 <= 0:
            form.add_error('monto_2', 'Ingresa el segundo monto.')
        if not cleaned.get('metodo_1'):
            form.add_error('metodo_1', 'Selecciona el primer método.')
        elif cleaned.get('metodo_1') == 'mixto':
            form.add_error('metodo_1', 'Selecciona un método individual para el primer pago.')
        if not cleaned.get('metodo_2'):
            form.add_error('metodo_2', 'Selecciona el segundo método.')
        elif cleaned.get('metodo_2') == 'mixto':
            form.add_error('metodo_2', 'Selecciona un método individual para el segundo pago.')
        if cleaned.get('metodo_1') == 'transferencia' and not cleaned.get('banco_1'):
            form.add_error('banco_1', 'Indica el banco del primer pago.')
        if cleaned.get('metodo_2') == 'transferencia' and not cleaned.get('banco_2'):
            form.add_error('banco_2', 'Indica el banco del segundo pago.')
        if cleaned.get('metodo_1') == 'transferencia' and cleaned.get('banco_1') == 'otro' and not cleaned.get('banco_otro_1'):
            form.add_error('banco_otro_1', 'Especifica el banco del primer pago.')
        if cleaned.get('metodo_2') == 'transferencia' and cleaned.get('banco_2') == 'otro' and not cleaned.get('banco_otro_2'):
            form.add_error('banco_otro_2', 'Especifica el banco del segundo pago.')
        if app_en_mixto:
            if cleaned.get('metodo_1') == 'tarjeta' and not cleaned.get('tarjeta_app_1'):
                form.add_error('tarjeta_app_1', 'Selecciona la tarjeta o aplicación del primer pago.')
            if cleaned.get('metodo_2') == 'tarjeta' and not cleaned.get('tarjeta_app_2'):
                form.add_error('tarjeta_app_2', 'Selecciona la tarjeta o aplicación del segundo pago.')
        if monto_1 + monto_2 != monto:
            form.add_error('monto_2', 'La suma de los pagos mixtos debe ser igual al monto del egreso.')


def _limpiar_pago_egreso(egreso):
    """Borra los datos de pago que no corresponden al método elegido."""
    if egreso.metodo != 'transferencia':
        egreso.banco = egreso.banco_otro = egreso.comprobante_url = ''
    elif egreso.banco != 'otro':
        egreso.banco_otro = ''
    if egreso.metodo != 'tarjeta':
        egreso.tarjeta_app = ''
    for n in (1, 2):
        metodo = getattr(egreso, f'metodo_{n}') if egreso.metodo == 'mixto' else ''
        if egreso.metodo != 'mixto':
            setattr(egreso, f'monto_{n}', None)
            setattr(egreso, f'metodo_{n}', '')
        if metodo != 'transferencia':
            setattr(egreso, f'banco_{n}', '')
        if metodo != 'transferencia' or getattr(egreso, f'banco_{n}') != 'otro':
            setattr(egreso, f'banco_otro_{n}', '')
        if metodo != 'tarjeta':
            setattr(egreso, f'tarjeta_app_{n}', '')


def _campo_oficina(campo):
    """Oficina del egreso: obligatoria (Guayaquil, Quito o General).

    En el modelo puede quedar vacía solo por los egresos viejos.
    """
    campo.required = True
    campo.choices = [('', '— Selecciona la oficina —'), *Egreso.SEDES_EGRESO]
    campo.error_messages['required'] = 'Elige la oficina de la que salió el dinero.'


def _campo_asesora(campo, actual_id=None):
    """Lista de asesoras activas (y la ya guardada, aunque ya no esté activa)."""
    asesoras = Q(is_active=True, groups__name__in=GRUPOS_ASESOR_COMERCIAL)
    if actual_id:
        asesoras |= Q(pk=actual_id)
    campo.queryset = User.objects.filter(asesoras).distinct().order_by('first_name', 'last_name', 'username')
    campo.label_from_instance = lambda user: user.get_full_name() or user.username


_BANCOS_EGRESO = [('', '— Selecciona el banco —')] + list(Egreso._meta.get_field('banco').choices)
_APPS_EGRESO = [('', '— Selecciona —')] + list(Egreso._meta.get_field('tarjeta_app').choices)
_METODOS_PARTE = [('', '— Método —')] + [m for m in Egreso.METODOS_PAGO if m[0] != 'mixto']


MENSAJE_REPUESTO_SIN_EQUIPO = (
    'Aquí «Repuestos» es solo para un equipo. Si el repuesto no es de ningún equipo '
    '(tinta, almohadillas, etc.), elige la categoría «Repuestos sin equipo».'
)


class EgresoSeguimientoForm(forms.ModelForm):
    """
    Egreso registrado desde Seguimiento de pago.

    Se guarda como cualquier egreso (Caja, Registro Administrativo, Egresos y
    exportación lo toman solos), pero no puede pasar del saldo disponible de la
    semana de su fecha: lo recaudado esa semana menos sus otros egresos.

    `semana` es el lunes de la hoja abierta: la fecha debe caer en esa semana.
    Para registrar en otra semana se abre su hoja.

    Según la categoría pide más datos: en «Repuestos» (repuesto para equipo),
    el equipo (sede G/U y número, que debe existir), y el técnico lo ve al
    finalizar ese equipo; en «Compra de equipo», el tipo de equipo. El método de pago es el de cualquier egreso, mixto incluido.

    Con `instance` edita un egreso ya registrado: su monto anterior ya está
    restado del saldo de la semana, así que no cuenta dos veces.
    """

    repuesto_alcance = forms.ChoiceField(
        label='¿Para qué es el repuesto?',
        choices=[('equipo', 'Para un equipo'), ('general', 'General (no aplica número de equipo)')],
        required=False, initial='equipo', widget=forms.RadioSelect,
    )
    repuesto_sede = forms.ChoiceField(
        label='Sede del equipo',
        choices=[('', '— Selecciona la sede —'), ('guayaquil', 'Guayaquil (G)'), ('quito', 'Quito (U)')],
        required=False, widget=forms.Select(attrs={'class': 'form-input'}),
    )
    repuesto_numero = forms.IntegerField(
        label='Número de equipo', required=False, min_value=1,
        widget=forms.NumberInput(attrs={'class': 'form-input', 'min': '1', 'placeholder': 'Ej.: 1014'}),
    )
    banco_1 = forms.ChoiceField(label='Banco', choices=_BANCOS_EGRESO, required=False,
                                widget=forms.Select(attrs={'class': 'form-input'}))
    banco_2 = forms.ChoiceField(label='Banco', choices=_BANCOS_EGRESO, required=False,
                                widget=forms.Select(attrs={'class': 'form-input'}))
    tarjeta_app_1 = forms.ChoiceField(label='Tarjeta / App', choices=_APPS_EGRESO, required=False,
                                      widget=forms.Select(attrs={'class': 'form-input'}))
    tarjeta_app_2 = forms.ChoiceField(label='Tarjeta / App', choices=_APPS_EGRESO, required=False,
                                      widget=forms.Select(attrs={'class': 'form-input'}))
    metodo_1 = forms.ChoiceField(label='Método', choices=_METODOS_PARTE, required=False,
                                 widget=forms.Select(attrs={'class': 'form-input'}))
    metodo_2 = forms.ChoiceField(label='Método', choices=_METODOS_PARTE, required=False,
                                 widget=forms.Select(attrs={'class': 'form-input'}))

    class Meta:
        model = Egreso
        fields = [
            'fecha', 'sede', 'concepto', 'asesora', 'categoria', 'monto',
            'compra_tipo_equipo', 'compra_tipo_equipo_otro',
            'metodo', 'banco', 'banco_otro', 'tarjeta_app', 'comprobante_url',
            'monto_1', 'metodo_1', 'banco_1', 'banco_otro_1', 'tarjeta_app_1',
            'monto_2', 'metodo_2', 'banco_2', 'banco_otro_2', 'tarjeta_app_2',
        ]
        labels = {
            'fecha': 'Fecha del egreso',
            'concepto': 'Nombre del producto',
            'asesora': 'Asesora que aplica el egreso',
            'categoria': 'Categoría',
            'monto': 'Monto (USD)',
            'compra_tipo_equipo': '¿Qué equipo vas a comprar?',
            'compra_tipo_equipo_otro': '¿Cuál?',
            'metodo': 'Método de pago',
            'banco': 'Banco',
            'banco_otro': 'Nombre del banco',
            'tarjeta_app': 'Tarjeta / App',
            'comprobante_url': 'Link del comprobante (opcional)',
            'monto_1': 'Monto',
            'banco_otro_1': 'Nombre del banco',
            'monto_2': 'Monto',
            'banco_otro_2': 'Nombre del banco',
        }
        error_messages = {
            'fecha': {'required': 'Elige la fecha del egreso.'},
            'concepto': {'required': 'Escribe el nombre del producto.'},
            'asesora': {
                'required': 'Selecciona la asesora que aplica el egreso.',
                'invalid_choice': 'Selecciona una asesora de la lista.',
            },
            'categoria': {'required': 'Selecciona la categoría.'},
            'monto': {'required': 'Escribe el monto del egreso.'},
        }
        widgets = {
            'fecha': forms.DateInput(attrs={'class': 'form-input', 'type': 'date'}, format='%Y-%m-%d'),
            'sede': forms.Select(attrs={'class': 'form-input'}),
            'concepto': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Ej.: Pasta térmica, cable HDMI…', 'maxlength': 200,
            }),
            'asesora': forms.Select(attrs={'class': 'form-input'}),
            'categoria': forms.Select(attrs={'class': 'form-input'}),
            'monto': forms.NumberInput(attrs={
                'class': 'form-input', 'step': '0.01', 'min': '0.01', 'inputmode': 'decimal',
            }),
            'compra_tipo_equipo': forms.Select(attrs={'class': 'form-input'}),
            'compra_tipo_equipo_otro': forms.TextInput(attrs={
                'class': 'form-input', 'placeholder': 'Ej.: Proyector', 'maxlength': 100,
            }),
            'metodo': forms.Select(attrs={'class': 'form-input'}),
            'banco': forms.Select(attrs={'class': 'form-input'}),
            'banco_otro': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Ej.: Cooperativa JEP'}),
            'tarjeta_app': forms.Select(attrs={'class': 'form-input'}),
            'comprobante_url': forms.URLInput(attrs={'class': 'form-input', 'placeholder': 'https://…'}),
            'monto_1': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0.01'}),
            'banco_otro_1': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Nombre del banco'}),
            'monto_2': forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0.01'}),
            'banco_otro_2': forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'Nombre del banco'}),
        }

    def __init__(self, *args, semana=None, **kwargs):
        from .seguimiento_pago import etiqueta_semana, fin_semana

        super().__init__(*args, **kwargs)
        self.saldo = None
        self.ingreso_repuesto = None
        # Al editar: lo que el egreso ya restaba del saldo, y de qué día.
        self.editando = bool(self.instance.pk)
        self.monto_original = self.instance.monto if self.editando else None
        self.fecha_original = self.instance.fecha if self.editando else None
        self.semana = semana
        self.domingo = fin_semana(semana) if semana else None
        self.etiqueta_semana = etiqueta_semana(semana) if semana else ''
        if semana:
            # El calendario solo deja elegir días de la hoja abierta.
            self.fields['fecha'].widget.attrs.update(
                min=semana.isoformat(), max=self.domingo.isoformat(),
            )
        # Activas, más la del egreso que se edita aunque ya no lo esté.
        qs_categorias = CategoriaEgreso.objects.filter(
            Q(activo=True) | Q(pk=self.instance.categoria_id)
        )
        categorias = list(qs_categorias)
        self.fields['categoria'].queryset = qs_categorias
        self.fields['categoria'].empty_label = '— Selecciona categoría —'
        _campo_oficina(self.fields['sede'])
        # Para mostrar los campos de cada categoría en el navegador.
        repuestos = [c.pk for c in categorias if c.es_repuestos]
        self.categorias_compra = [c.pk for c in categorias if c.es_compra_equipo]
        # «Repuestos» es el repuesto para un equipo (sede + número): el técnico lo
        # ve al finalizar ese equipo. Los de ningún equipo van en «Repuestos sin
        # equipo»; solo un egreso viejo de repuesto general sigue como general.
        self.categorias_repuestos = repuestos
        self.permite_repuesto_general = bool(
            self.editando and self.instance.categoria_id in repuestos
            and self.instance.ingreso_repuesto_id is None
        )
        self.mensaje_repuesto_sin_equipo = MENSAJE_REPUESTO_SIN_EQUIPO
        if repuestos:
            ids_repuestos = set(repuestos)
            self.fields['categoria'].label_from_instance = (
                lambda c: f'{c.nombre} para equipo' if c.pk in ids_repuestos else str(c)
            )
        if not self.permite_repuesto_general:
            self.initial['repuesto_alcance'] = 'equipo'
        if self.editando:
            # El equipo del repuesto no es un campo del modelo: se propone el guardado.
            equipo = self.instance.ingreso_repuesto
            if equipo is not None:
                self.initial.setdefault('repuesto_alcance', 'equipo')
                self.initial.setdefault('repuesto_sede', equipo.sede)
                self.initial.setdefault('repuesto_numero', equipo.numero_equipo)
            elif self.instance.categoria_id in self.categorias_repuestos:
                self.initial.setdefault('repuesto_alcance', 'general')
        _campo_asesora(self.fields['asesora'], self.instance.asesora_id)
        self.fields['asesora'].required = True
        self.fields['asesora'].empty_label = '— Selecciona la asesora —'
        self.fields['compra_tipo_equipo'].choices = [('', '— Selecciona el tipo de equipo —')] + [
            (valor, 'Otro' if valor == 'otro' else nombre) for valor, nombre in TIPOS_EQUIPO
        ]
        self.fields['banco'].choices = _BANCOS_EGRESO
        self.fields['tarjeta_app'].choices = _APPS_EGRESO
        self.fields['metodo'].choices = list(Egreso.METODOS_PAGO)

    def clean(self):
        from .seguimiento_pago import saldo_semana
        from .templatetags.econotec_extras import dinero_signo

        cleaned = super().clean()
        fecha = cleaned.get('fecha')
        monto = cleaned.get('monto')
        if fecha and self.semana and not (self.semana <= fecha <= self.domingo):
            self.add_error('fecha', (
                f'La fecha debe ser de esta semana ({self.etiqueta_semana}). '
                'Para registrar un egreso de otra semana, abre su hoja en las pestañas de abajo.'
            ))
            fecha = None

        self._clean_categoria(cleaned)
        if monto is not None and monto > 0:
            _validar_pago_egreso(self, cleaned, monto, app_en_mixto=True)

        if monto is not None and monto <= 0:
            self.add_error('monto', 'El monto debe ser mayor que cero.')
        elif fecha and monto is not None:
            self.saldo = saldo_semana(fecha)
            disponible = self.saldo['disponible']
            misma_semana = bool(
                self.editando and self.saldo['lunes'] <= self.fecha_original <= self.saldo['domingo']
            )
            if misma_semana:
                # El saldo ya tiene restado este mismo egreso: se le devuelve.
                disponible += self.monto_original
            # Si al editar no sube el monto, no hay nada nuevo que revisar.
            sin_subir = misma_semana and monto <= self.monto_original
            if monto > disponible and not sin_subir:
                self.add_error('monto', (
                    f'El egreso supera el saldo disponible de la semana {self.saldo["etiqueta"]} '
                    f'({dinero_signo(disponible)}).'
                ))
        return cleaned

    def _clean_categoria(self, cleaned):
        """Datos extra de «Repuestos» y «Compra de equipo»."""
        categoria = cleaned.get('categoria')
        if categoria is not None and categoria.es_repuestos:
            alcance = cleaned.get('repuesto_alcance')
            if not self.permite_repuesto_general and alcance != 'general':
                # Repuestos para equipo: el número del equipo es obligatorio.
                alcance = cleaned['repuesto_alcance'] = 'equipo'
            if alcance == 'general' and not self.permite_repuesto_general:
                self.add_error('repuesto_alcance', MENSAJE_REPUESTO_SIN_EQUIPO)
            elif alcance not in ('equipo', 'general'):
                self.add_error('repuesto_alcance', 'Indica si el repuesto es para un equipo o general.')
            elif alcance == 'equipo':
                sede = cleaned.get('repuesto_sede')
                numero = cleaned.get('repuesto_numero')
                if not sede:
                    self.add_error('repuesto_sede', 'Elige la sede del equipo.')
                if not numero and 'repuesto_numero' not in self.errors:
                    self.add_error('repuesto_numero', 'Escribe el número del equipo.')
                if sede and numero:
                    self.ingreso_repuesto = (
                        IngresoEquipo.objects.filter(sede=sede, numero_equipo=numero)
                        .select_related('cliente').first()
                    )
                    if self.ingreso_repuesto is None:
                        codigo = f"{SEDE_PREFIJOS.get(sede, '')}{numero}"
                        self.add_error('repuesto_numero', f'No existe el equipo {codigo} en el sistema.')

        if categoria is not None and categoria.es_compra_equipo:
            tipo = cleaned.get('compra_tipo_equipo')
            if not tipo:
                self.add_error('compra_tipo_equipo', 'Elige qué equipo vas a comprar.')
            elif tipo == 'otro' and not (cleaned.get('compra_tipo_equipo_otro') or '').strip():
                self.add_error('compra_tipo_equipo_otro', 'Escribe qué equipo vas a comprar.')
            elif tipo != 'otro':
                cleaned['compra_tipo_equipo_otro'] = ''
        else:
            cleaned['compra_tipo_equipo'] = ''
            cleaned['compra_tipo_equipo_otro'] = ''

    def save(self, commit=True):
        egreso = super().save(commit=False)
        egreso.ingreso_repuesto = self.ingreso_repuesto
        egreso.compra_tipo_equipo_otro = (egreso.compra_tipo_equipo_otro or '').strip()
        _limpiar_pago_egreso(egreso)
        if commit:
            egreso.save()
        return egreso


# ─────────────────────────────────────────────────────────
# Avisos del panel principal (solo admin)
# ─────────────────────────────────────────────────────────

class AvisoPanelForm(forms.ModelForm):
    class Meta:
        model = AvisoPanel
        fields = ['titulo', 'mensaje', 'tipo', 'fecha_inicio', 'fecha_fin', 'activo']
        widgets = {
            'titulo': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'Ej: Cerrado por feriado el 25/07',
            }),
            'mensaje': forms.Textarea(attrs={
                'class': 'form-input', 'rows': 4,
                'placeholder': 'Mensaje que verán todos en el inicio…',
            }),
            'tipo': forms.Select(attrs={'class': 'form-input'}),
            'fecha_inicio': forms.DateInput(
                attrs={'class': 'form-input', 'type': 'date'}, format='%Y-%m-%d'),
            'fecha_fin': forms.DateInput(
                attrs={'class': 'form-input', 'type': 'date'}, format='%Y-%m-%d'),
            'activo': forms.CheckboxInput(attrs={'class': 'form-check'}),
        }

    def clean(self):
        cleaned = super().clean()
        ini = cleaned.get('fecha_inicio')
        fin = cleaned.get('fecha_fin')
        if ini and fin and fin < ini:
            self.add_error('fecha_fin', 'La fecha final no puede ser anterior a la fecha de inicio.')
        return cleaned


class RepuestoTecnicoPagoForm(BancoRepuestosMixin, forms.Form):
    """
    Solo el admin, desde «Egresos de la semana» de Seguimiento de pago: corrige
    el valor y la forma de pago (con su banco) del repuesto que declaró el
    técnico al finalizar el equipo.

    Se guarda donde lo declaró el técnico (la finalización para el primero,
    RepuestoTecnicoAdicional para los demás) y su egreso se actualiza solo
    (repuestos_equipo.sincronizar_egreso_tecnico), así se ve igual en todas las
    pantallas. El nombre del repuesto, la fecha y lo demás no cambian.
    """
    costo_repuestos = forms.DecimalField(
        label='Monto', max_digits=10, decimal_places=2,
        widget=forms.NumberInput(attrs={'class': 'form-input', 'step': '0.01', 'min': '0.01', 'inputmode': 'decimal'}),
    )
    forma_pago_repuestos = forms.ChoiceField(
        label='Forma de pago', choices=SalidaEquipo.FORMAS_PAGO_REPUESTOS,
        widget=forms.Select(attrs={'class': 'form-input'}),
        error_messages={'required': 'Indica si el repuesto se pagó en efectivo, por transferencia o con Payphone.'},
    )
    banco_repuestos = forms.ChoiceField(
        label='¿De qué banco fue la transferencia?', required=False,
        choices=[('', 'Elige el banco')] + list(IngresoEquipo.BANCOS),
        widget=forms.Select(attrs={'class': 'form-input'}),
    )
    banco_otro_repuestos = forms.CharField(
        label='Nombre del banco', required=False, max_length=100,
        widget=forms.TextInput(attrs={'class': 'form-input'}),
    )

    CAMPOS = ('costo_repuestos', 'forma_pago_repuestos', 'banco_repuestos', 'banco_otro_repuestos')

    # Campo del formulario → campo de RepuestoTecnicoAdicional.
    CAMPOS_ADICIONAL = {
        'costo_repuestos': 'costo', 'forma_pago_repuestos': 'forma_pago',
        'banco_repuestos': 'banco', 'banco_otro_repuestos': 'banco_otro',
    }

    def __init__(self, *args, egreso=None, **kwargs):
        """`egreso` es el egreso «Del técnico» que se corrige."""
        self.salida = egreso.salida_repuesto if egreso is not None else None
        self.adicional = egreso.repuesto_adicional if egreso is not None else None
        super().__init__(*args, **kwargs)

    def clean_costo_repuestos(self):
        costo = self.cleaned_data['costo_repuestos']
        if costo <= 0:
            raise forms.ValidationError('El monto debe ser mayor a $0.')
        return costo

    def clean(self):
        cleaned = super().clean()
        self._clean_banco_repuestos(cleaned)
        return cleaned

    def save(self):
        """Guarda solo estos campos donde los declaró el técnico y actualiza su egreso."""
        if self.adicional is not None:
            for campo, destino in self.CAMPOS_ADICIONAL.items():
                setattr(self.adicional, destino, self.cleaned_data[campo])
            self.adicional.save(update_fields=list(self.CAMPOS_ADICIONAL.values()))
            from .repuestos_equipo import sincronizar_egreso_tecnico
            sincronizar_egreso_tecnico(self.salida)
            return self.adicional
        # El primero está en la finalización: su señal post_save actualiza el egreso.
        for campo in self.CAMPOS:
            setattr(self.salida, campo, self.cleaned_data[campo])
        self.salida.save(update_fields=list(self.CAMPOS))
        return self.salida
