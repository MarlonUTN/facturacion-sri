from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from .forms_catalogos import ClienteForm, ProductoForm
from .mixins import EmisorRequiredMixin
from .models import Cliente, Producto


class ClienteListCreateView(EmisorRequiredMixin, View):
    template_name = 'portal/facturador/clientes_lista.html'

    def _contexto(self, request, form=None, mostrar_form=False):
        q = (request.GET.get('q') or '').strip()
        qs = Cliente.objects.filter(emisor=request.emisor).order_by('razon_social')
        if q:
            qs = qs.filter(
                Q(identificacion__icontains=q)
                | Q(razon_social__icontains=q)
                | Q(email__icontains=q)
            )
        return {
            'area_activa': 'portal',
            'nav_seccion': 'clientes',
            'emisor': request.emisor,
            'emisor_propio': request.emisor,
            'clientes': qs,
            'q': q,
            'form': form or ClienteForm(emisor=request.emisor),
            'mostrar_form': mostrar_form,
        }

    def get(self, request):
        abrir = request.GET.get('nuevo') == '1'
        return render(request, self.template_name, self._contexto(request, mostrar_form=abrir))

    def post(self, request):
        form = ClienteForm(request.POST, emisor=request.emisor)
        if form.is_valid():
            cliente = form.save()
            messages.success(request, f'Cliente {cliente.razon_social} ({cliente.identificacion}) guardado.')
            return redirect('portal:clientes_lista')

        messages.error(request, 'Corrige los errores en el formulario del cliente.')
        return render(
            request,
            self.template_name,
            self._contexto(request, form=form, mostrar_form=True),
        )


class ClienteEditarView(EmisorRequiredMixin, View):
    template_name = 'portal/facturador/cliente_editar.html'

    def _contexto(self, request, cliente, form):
        return {
            'area_activa': 'portal',
            'nav_seccion': 'clientes',
            'emisor': request.emisor,
            'emisor_propio': request.emisor,
            'cliente': cliente,
            'form': form,
        }

    def get(self, request, cliente_id):
        cliente = get_object_or_404(Cliente, pk=cliente_id, emisor=request.emisor)
        form = ClienteForm(instance=cliente, emisor=request.emisor)
        return render(request, self.template_name, self._contexto(request, cliente, form))

    def post(self, request, cliente_id):
        cliente = get_object_or_404(Cliente, pk=cliente_id, emisor=request.emisor)
        form = ClienteForm(request.POST, instance=cliente, emisor=request.emisor)
        if form.is_valid():
            form.save()
            messages.success(request, f'Datos de {cliente.razon_social} actualizados.')
            return redirect('portal:clientes_lista')
        return render(request, self.template_name, self._contexto(request, cliente, form))


class ClienteEliminarView(EmisorRequiredMixin, View):
    def post(self, request, cliente_id):
        cliente = get_object_or_404(Cliente, pk=cliente_id, emisor=request.emisor)
        nombre = cliente.razon_social
        cliente.delete()
        if request.headers.get('HX-Request') == 'true':
            return HttpResponse('')
        messages.success(request, f'Cliente {nombre} eliminado de tu catálogo.')
        return redirect('portal:clientes_lista')


class ProductoListCreateView(EmisorRequiredMixin, View):
    template_name = 'portal/facturador/productos_lista.html'

    def _contexto(self, request, form=None, mostrar_form=False):
        q = (request.GET.get('q') or '').strip()
        qs = Producto.objects.filter(emisor=request.emisor).order_by('descripcion')
        if q:
            qs = qs.filter(Q(codigo__icontains=q) | Q(descripcion__icontains=q))
        return {
            'area_activa': 'portal',
            'nav_seccion': 'productos',
            'emisor': request.emisor,
            'emisor_propio': request.emisor,
            'productos': qs,
            'q': q,
            'form': form or ProductoForm(emisor=request.emisor),
            'mostrar_form': mostrar_form,
        }

    def get(self, request):
        abrir = request.GET.get('nuevo') == '1'
        return render(request, self.template_name, self._contexto(request, mostrar_form=abrir))

    def post(self, request):
        form = ProductoForm(request.POST, emisor=request.emisor)
        if form.is_valid():
            prod = form.save()
            messages.success(request, f'Producto/Servicio [{prod.codigo}] {prod.descripcion} guardado.')
            return redirect('portal:productos_lista')

        messages.error(request, 'Corrige los errores en el formulario del producto.')
        return render(
            request,
            self.template_name,
            self._contexto(request, form=form, mostrar_form=True),
        )


class ProductoEditarView(EmisorRequiredMixin, View):
    template_name = 'portal/facturador/producto_editar.html'

    def _contexto(self, request, producto, form):
        return {
            'area_activa': 'portal',
            'nav_seccion': 'productos',
            'emisor': request.emisor,
            'emisor_propio': request.emisor,
            'producto': producto,
            'form': form,
        }

    def get(self, request, producto_id):
        producto = get_object_or_404(Producto, pk=producto_id, emisor=request.emisor)
        form = ProductoForm(instance=producto, emisor=request.emisor)
        return render(request, self.template_name, self._contexto(request, producto, form))

    def post(self, request, producto_id):
        producto = get_object_or_404(Producto, pk=producto_id, emisor=request.emisor)
        form = ProductoForm(request.POST, instance=producto, emisor=request.emisor)
        if form.is_valid():
            form.save()
            messages.success(request, f'Producto [{producto.codigo}] actualizado.')
            return redirect('portal:productos_lista')
        return render(request, self.template_name, self._contexto(request, producto, form))


class ProductoEliminarView(EmisorRequiredMixin, View):
    def post(self, request, producto_id):
        producto = get_object_or_404(Producto, pk=producto_id, emisor=request.emisor)
        etiqueta = f'[{producto.codigo}] {producto.descripcion}'
        producto.delete()
        if request.headers.get('HX-Request') == 'true':
            return HttpResponse('')
        messages.success(request, f'Producto {etiqueta} eliminado.')
        return redirect('portal:productos_lista')
